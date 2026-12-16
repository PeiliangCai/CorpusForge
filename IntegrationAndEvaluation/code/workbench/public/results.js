import {
  action, details, diagnosticList, disabled, download, facts, field, formattedDate, h, hint, localUrl,
  materialOptions, option, pill, quote, raw, referenceText, sectionHead, stageAction, status, statusPill, submit,
} from './components.js';

export const roundLabels = { generated: '已生成', screened: '已筛选', recorded: '已登记' };
const labels = { pass: '覆盖已确认规则', partial: '部分覆盖', unsupported: '未达能力要求', engineering_only: '工程试算' };
const factsLabels = {
  case_id: '病例',
  slice_index: '轴位层索引',
  source_diameter_mm: '原片长径（mm）',
  candidate_diameter_mm: '候选长径（mm）',
  changed_image_pixels: '变化像素',
  changed_permitted_neighbor_pixels: '允许区域内的邻近变化像素',
  outside_allowed_image_pixels: '允许区域外变化像素',
  same_lesion: '同一病灶',
  neighboring_structures_status: '邻近结构核验',
};
const reasonLabels = {
  unchanged_image: '候选与原片像素相同',
  unannotated_neighboring_structures_unverified: '未标注邻近结构待独立复核',
  neighboring_structure_abnormality: '邻近结构出现异常',
  target_differs_from_bound_source_lesion: '候选的目标与已绑定病灶不同',
  automatic_localization_wrong_target: '自动定位未命中原目标',
  automatic_localization_requires_independent_target_review: '自动定位需独立核对目标',
};

export function runValid(run) {
  return run?.status === 'completed' && run.result?.modelValid === true && run.purpose === 'modeling';
}

function runPicker(state) {
  if (!state.detail?.runs?.length) return '';
  return field('T2 建模运行', `<select data-change="run"${disabled(state.busy)}>
    ${state.detail.runs.map((item) => option(item.id,
      `修订 ${item.config_revision} · ${status(item.status)[0]} · ${formattedDate(item.started_at)} · ${item.id.slice(0, 8)}`,
      state.runId)).join('')}
  </select>`);
}

function counts(job) {
  return facts([
    ['已生成候选', job.counts.generated],
    ['已入选图文对', job.counts.selected],
    ['待补目标对数', job.counts.missing],
    ['剩余候选额度', job.counts.remaining],
  ]);
}

function roundList(job) {
  if (!job?.rounds?.length) return '<p class="empty">还没有正式生成轮次。</p>';
  return `<ol class="round-list">
    ${job.rounds.map((round) => `<li class="round-item">
      <div class="row"><strong>第 ${h(round.number)} 轮</strong>${pill(roundLabels[round.status] || status(round.status)[0])}</div>
      <p class="small muted">申请 ${h(round.requested)} 份 · 生成 ${h(round.generated)} 份 · 入选 ${h(round.selected ?? 0)} 对</p>
      ${round.screeningStatuses ? `<div class="stat-pills">
        ${Object.entries(round.screeningStatuses).map(([value, number]) => pill(`${status(value)[0]} ${number}`, 'neutral')).join('')}
      </div>` : ''}
    </li>`).join('')}
  </ol>`;
}

function phaseSummary(job, stage) {
  if (!job) return '';
  const phase = job.phases?.[stage];
  const current = status(job.status);
  return `<article class="surface">
    <div class="panel-heading"><h3>本批运行</h3>${pill(...current)}</div>
    <div class="phase-line">
      ${phase?.message ? `<p class="small phase-message">${h(phase.message)}</p>` : ''}
      ${job.reason?.message && job.reason.message !== phase?.message ? `<p class="small muted phase-message">${h(job.reason.message)}</p>` : ''}
    </div>
    ${counts(job)}
  </article>`;
}

function capabilitySummary(job) {
  const capability = job?.capability;
  if (!capability) return '';
  const report = capability.report ?? capability;
  const outcome = labels[report.disposition] ?? report.disposition ?? report.status;
  return `<article class="surface stack-tight">
    <div class="panel-heading"><h3>T3 能力回传</h3>${outcome ? pill(outcome, report.disposition === 'pass' ? 'positive' : 'warning') : ''}</div>
    ${facts([['覆盖组合', report.coverage?.proven?.length], ['未覆盖组合', report.coverage?.missing?.length]])}
    ${details('查看能力回传内容', 'capability', raw(capability))}
  </article>`;
}

function executionForm(state) {
  const job = state.job;
  const run = state.run;
  const materials = state.intake?.materials ?? [];
  const materialId = job?.inputsLocked ? job.materialId : state.materialId;
  const material = materials.find((item) => item.available && item.id === materialId);
  const latest = state.detail?.revision;
  const current = run?.config_revision === latest && state.detail?.confirmation;
  const ready = runValid(run) && current && !state.runUnavailable;
  const materialBound = run?.snapshot?.confirmed_values?.references?.some((reference) =>
    reference.materialRegistryId === material?.id || (!reference.materialRegistryId && material?.references?.some(({ id }) => id === reference.id)));
  const controlsLocked = state.busy || job?.active || Boolean(job?.inputsLocked);
  const settings = { ...material?.defaults, ...job?.settings, ...state.jobSettings };
  const candidateLimit = run?.snapshot?.confirmed_values?.candidateLimit ?? state.detail.config.candidateLimit;
  const number = (name, label, min, max) => field(label, `<input data-job-setting="${name}" name="${name}" type="number" min="${min}" max="${max}" step="1"
    value="${h(settings[name])}"${disabled(controlsLocked)}>`);
  const method = field('搜索方法', `<select name="method" data-job-setting="method"${disabled(controlsLocked)}>
    ${option('', '使用素材或服务默认', settings.method ?? '')}
    ${['mscea', 'mhoa', 'hybrid'].map((name) => option(name, name === 'hybrid' ? '混合搜索' : name.toUpperCase(), settings.method)).join('')}
  </select>`);
  const advanced = details('生成设置', 'job-settings', `<div class="split three">
    ${number('firstCount', '首轮候选数', 1, candidateLimit ?? Number.MAX_SAFE_INTEGER)}${method}${number('seed', '随机种子', 0, Number.MAX_SAFE_INTEGER)}
    ${number('budget', '搜索求值预算', 1, 100_000)}${number('population', '种群大小', 1, 1_000)}
    ${number('controls', '控制点数', 3, 4_096)}${number('marginPx', '允许边缘（px）', 1, 4_096)}
    ${number('maxDisplacementPx', '最大位移（px）', 1, 4_096)}
  </div>`);
  const unavailable = !ready || !material || !materialBound || job?.active || state.busy || Boolean(job && !job.canRetry);
  const text = job?.active ? '流水线运行中' : job ? '重试本批运行' : '启动 T3–T5';
  const warning = !ready ? run && run.config_revision !== latest
    ? '此运行属于历史修订，可查看已有批次。新批次使用当前已确认的建模运行。'
    : '当前修订尚无已确认且通过校验的正式模型。' : !material ? '选择可用的已登记素材。'
    : !materialBound ? '请在 T2 将这项素材绑定到本版采用的倾向。' : '';
  return `<article class="surface stack">
    <div class="panel-heading"><h3>启动或恢复生成</h3>${job ? statusPill(job.status) : ''}</div>
    <form class="stack-tight" data-submit="start-job">
      ${runPicker(state)}
      ${field('本次生成使用的素材', `<select data-change="material"${disabled(controlsLocked)}>
        ${materialOptions(materials, materialId)}</select>`)}
      ${material?.message ? hint(material.message, 'warning') : ''}
      ${advanced}
      ${warning ? hint(warning, 'warning') : ''}
      <div class="actions">${submit(text, { primary: true, unavailable })}
        ${warning || !run ? stageAction('查看需求与建模', 't2') : ''}
        ${job?.rounds?.length ? stageAction('查看筛选与配文', 't4') : ''}
      </div>
    </form>
  </article>`;
}

function renderGeneration(state) {
  const job = state.job;
  return `${sectionHead('t3')}
    <div class="stage-grid">
      <div class="stack">
        ${executionForm(state)}
        <article class="surface"><div class="panel-heading"><h3>生成轮次</h3></div>${roundList(job)}</article>
      </div>
      <aside class="stack">${phaseSummary(job, 't3')}${capabilitySummary(job)}</aside>
    </div>`;
}

function samplePill(sample) {
  return sample.selected ? pill('已入选', 'positive') : statusPill(sample.status);
}

function reasonText(reason) {
  if (typeof reason === 'string') return reasonLabels[reason] ?? status(reason)[0];
  return reason.message ?? reason.description ?? reason.code ?? JSON.stringify(reason);
}

function sampleList(samples, rounds) {
  if (!samples.length) return '<p class="empty">这组条件下没有可展示的候选。</p>';
  const byRound = new Map(rounds.map((row) => [row.id, row.number]));
  return `<ul class="sample-list">${samples.map((sample) => `<li>
    <div class="stack-tight">
      <div class="sample-row">${samplePill(sample)}${byRound.has(sample.roundId) ? `<span class="detail-meta">第 ${h(byRound.get(sample.roundId))} 轮</span>` : ''}</div>
      <p class="mono detail-meta break">${h(sample.id)}</p>
      ${sample.reasons?.length ? `<p class="small muted">${h(sample.reasons.map(reasonText).join(' · '))}</p>` : ''}
    </div>
    ${action('查看候选', 'sample', { value: sample.id })}
  </li>`).join('')}</ul>`;
}

function reviewPanel(state) {
  const job = state.job;
  const feedback = state.detail.feedback ?? [];
  if (!job?.feedback?.length && !feedback.length) return '';
  const original = job?.runId ?? feedback[0]?.generation_binding?.run_id;
  const revised = state.detail.runs.find((run) => run.id !== original && run.config_revision === state.detail.revision
    && run.config_revision > (job?.revision ?? 0) && run.status === 'completed' && run.purpose === 'modeling');
  return `<article class="surface warning-panel stack-tight">
    <div class="panel-heading"><h3>规则退回与复核</h3></div>
    ${feedback.length ? `<p class="small muted">${feedback.length} 条规则差异已登记到 T2。核对原句，修改并确认后可用新版模型复核原候选。</p>` : ''}
    ${job?.rechecks?.length ? details('查看新版复核记录', 'rule-rechecks', raw(job.rechecks)) : ''}
    <div class="actions">
      ${stageAction('查看 T2 退回记录', 't2')}
      ${job && revised && !job.active && (job.reviewRunId !== revised.id || job.canRetry)
        ? action(job.reviewRunId === revised.id ? '重试新版规则复核' : '用新版规则复核原候选', 'recheck', {
          primary: true, value: revised.id, unavailable: state.busy,
        }) : ''}
      ${!job && original && original !== state.runId ? action('打开原批次', 'review-origin', { value: original, primary: true, unavailable: state.busy }) : ''}
    </div>
  </article>`;
}

function beforeJob(state) {
  const message = state.runUnavailable ? '无法读取选中的建模运行，请重新选择或刷新。'
    : state.run && !runValid(state.run) ? '所选的建模运行还没有生成批次。' : '当前建模运行还没有启动增广。';
  return `<article class="surface stack"><div class="panel-heading"><h3>当前批次</h3>${pill('未就绪')}</div>
    ${runPicker(state)}<p class="small muted">${message}</p>
    <div class="actions">${stageAction('去增广阶段', 't3', true)}${stageAction('查看需求与建模', 't2')}</div>
  </article>`;
}

function renderScreening(state) {
  const job = state.job;
  const header = sectionHead('t4', job ? stageAction('查看验收与交付', 't5') : '');
  if (!job) return `${header}<div class="stage-grid"><div class="stack">${beforeJob(state)}</div><aside class="stack">${reviewPanel(state)}</aside></div>`;
  const rounds = job.rounds ?? [];
  const hasRound = rounds.some(({ id }) => id === state.screeningRound);
  const currentRound = hasRound ? state.screeningRound : '';
  const candidates = (job.samples ?? []).filter((sample) => !currentRound || sample.roundId === currentRound);
  const filter = rounds.length ? field('按轮次筛选', `<select data-change="screening-round">
    ${option('', '全部轮次', currentRound)}
    ${rounds.map((round) => option(round.id, `第 ${round.number} 轮`, currentRound)).join('')}
  </select>`) : '';
  return `${header}
    <div class="stage-grid">
      <div class="stack">
        <article class="surface"><div class="panel-heading"><h3>筛选记录</h3>${runPicker(state)}</div>${roundList(job)}</article>
        <article class="surface"><div class="panel-heading"><h3>候选与配文</h3>${filter}</div>
          ${job.previewUnavailable ? hint('预览服务当前不可用，请在验收阶段下载已核验的资料。', 'warning') : sampleList(candidates, rounds)}</article>
      </div>
      <aside class="stack">${phaseSummary(job, 't4')}${reviewPanel(state)}</aside>
    </div>`;
}

function sampleCards(samples, rounds = []) {
  if (!samples.length) return '<p class="empty">当前尚无已入选的图文对。</p>';
  const byRound = new Map(rounds.map((round) => [round.id, round.number]));
  return samples.map((sample, index) => {
    const candidate = localUrl(sample.candidateUrl);
    const round = byRound.get(sample.roundId);
    return `<article class="sample-card">
      <div class="stack-tight">
        <div class="row"><h4>图文对 ${index + 1}</h4>${round ? pill(`第 ${round} 轮`) : ''}</div>
        <p class="caption small">${h(sample.caption ?? '没有可读配文')}</p>
        <div class="actions">${action('查看图文与核验', 'sample', { value: sample.id })}</div>
      </div>
      ${candidate ? `<figure><img src="${candidate}" loading="${index === 0 ? 'eager' : 'lazy'}" alt="入选候选 ${index + 1} 的 CT 切片与标注">
        <figcaption>候选切片与标注</figcaption></figure>` : '<div class="empty">暂无候选预览图</div>'}
    </article>`;
  }).join('');
}

function renderDelivery(state) {
  const job = state.job;
  const header = sectionHead('t5', job ? stageAction('查看逐轮筛选', 't4') : '');
  if (!job) return `${header}${beforeJob(state)}`;
  const { downloads, counts: total, rounds, samples, metrics } = job;
  const delivered = Boolean(downloads.zip);
  const verified = job.phases?.t5?.status === 'completed';
  const checks = [
    ['验收范围', '当前任务的工程验收'],
    ['可交付图文对', downloads.zip ? total.selected : '暂无可下载图文对'],
    ['最终校验', verified ? '交付证据已读回' : status(job.phases?.t5?.status)[0]],
    ['累计候选', `${total.generated} / ${total.limit}`],
    ['轮数', rounds.length],
    ['建模后吞吐量（对/秒）', Number.isFinite(metrics?.qualified_pairs_per_second) ? metrics.qualified_pairs_per_second.toFixed(3) : null],
  ];
  return `${header}
    <div class="stage-grid">
      <div class="stack">
        <article class="surface ${delivered ? 'accent' : ''} stack">
          <div class="panel-heading"><div><h3>本次任务交付</h3><p class="small muted">${h(job.reason?.message ?? job.phases?.t5?.message ?? '等待批次验收。')}</p></div>${statusPill(job.status)}</div>
          <div class="actions">
            ${download('下载交付 ZIP', downloads.zip, true)}
            ${download('下载复核证据 ZIP', downloads.evidence)}
            ${download('下载验收报告 JSON', downloads.report)}
            ${runPicker(state)}
          </div>
        </article>
        <article class="surface stack"><div class="panel-heading"><h3>入选图文对</h3></div>
          ${job.previewUnavailable ? hint('预览服务当前不可用，入选切片和配文仍可在已核验的 ZIP 中查看。', 'warning')
            : sampleCards(samples.filter((sample) => sample.selected), rounds)}</article>
      </div>
      <aside class="stack">
        <article class="surface">
          <div class="panel-heading"><h3>验收摘要</h3></div>
          ${facts(checks)}
          ${Number.isFinite(metrics?.qualified_pairs_per_second)
            ? '<p class="detail-meta">吞吐量从接收已确认的建模运行开始计时，到交付证据核验结束。</p>' : ''}
          <p class="detail-meta">下游读片效果需用已指定的训练模型和独立病例另行对照。</p>
        </article>
        ${reviewPanel(state)}
      </aside>
    </div>`;
}

export function sampleDialog(sample, rounds) {
  const original = localUrl(sample.originalUrl);
  const candidate = localUrl(sample.candidateUrl);
  const round = rounds.find(({ id }) => id === sample.roundId);
  const basis = sample.captionBasis;
  const compare = `<div class="comparison">
      ${original ? `<figure><img src="${original}" alt="原始 CT 切片及标注"><figcaption>原始切片与标注</figcaption></figure>` : '<div class="empty">暂无原始预览图</div>'}
      ${candidate ? `<figure><img src="${candidate}" alt="候选 CT 切片及标注"><figcaption>候选切片与标注</figcaption></figure>` : '<div class="empty">暂无候选预览图</div>'}
    </div>`;
  const checks = Object.entries(factsLabels).map(([key, label]) => {
    const value = sample.facts?.[key];
    if (key.endsWith('diameter_mm') && Number.isFinite(value)) return [label, value.toFixed(3)];
    if (typeof value === 'boolean') return [label, value ? '是' : '否'];
    if (value === 'pixel_and_label_protection_only') return [label, '像素与标注保护检查'];
    return [label, value];
  });
  return `<div class="stack">
    <div class="sample-row">${samplePill(sample)}${round ? pill(`第 ${round.number} 轮`) : ''}
      <span class="mono detail-meta break">${h(sample.id)}</span></div>
    ${compare}
    <div class="stack-tight"><h3 class="small">读片配文</h3>
      ${sample.caption ? `<p class="caption">${h(sample.caption)}</p>` : '<p class="small muted">该候选没有交付配文。</p>'}</div>
    <div class="stack-tight"><h3 class="small">核验记录</h3>
      ${diagnosticList(sample.reasons?.map((item) => ({ message: reasonText(item) })))}
      ${facts(checks)}
      ${sample.facts ? details('查看全部核验字段', 'sample-facts', raw(sample.facts)) : ''}
      ${basis && Object.keys(basis).length ? details('查看配文依据', 'caption-basis', raw(basis)) : ''}
    </div>
    ${sample.source?.text || referenceText(sample.source) ? `<div class="stack-tight"><h3 class="small">来源依据</h3>
      <p class="detail-meta">${h(referenceText(sample.source))}</p>${sample.source.text ? quote(sample.source.text) : ''}</div>` : ''}
  </div>`;
}

export function renderResults(state) {
  if (!state.detail) return `${sectionHead(state.stage)}
    <article class="surface"><h3>选择研究任务</h3><p class="small muted">新建或恢复任务后可查看各阶段的实际进展。</p>
      <div class="actions">${action('恢复任务', 'tasks', { primary: true })}${action('新建研究任务', 'new')}</div></article>`;
  if (state.stage === 't3') return renderGeneration(state);
  if (state.stage === 't4') return renderScreening(state);
  return renderDelivery(state);
}
