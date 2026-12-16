import {
  action, checked, details, diagnosticList, disabled, download, enc, facts, field, formattedDate, h, hint,
  materialOptions, option, pill, quote, referenceText, sectionHead, stageAction, statusPill, submit,
} from './components.js';

const requirementKinds = {
  measurement_range: '定量范围', preserve_finding: '保留征象', strengthen_finding: '强化已描述征象',
  batch_share: '整批占比', clarify: '需要澄清',
};
const augmentation = { preserve_finding: '保留原有征象', task_defined: '按任务明确定义' };

export function taskMaterialId(detail) {
  const candidates = new Set((detail?.config?.references ?? []).map((item) => item.materialRegistryId).filter(Boolean));
  return candidates.size === 1 ? [...candidates][0] : '';
}

export function publicPreparation(state) {
  const detail = state.detail;
  const material = state.intake?.materials?.find((item) => item.publicDraft && item.available && item.id === state.materialId);
  const preset = state.intake?.presets?.find((item) => item.id === 'med03-report-size');
  const source = preset && detail?.background?.find((item) => item.sourceRef?.documentId === preset.paperId
    && item.sourceRef.physicalPage === preset.physicalPage && item.sourceRef.fileSha256 === preset.fileSha256
    && item.originalText === preset.originalText);
  return material && source && !detail.confirmation && !detail.tendencies.length && !detail.config.references.length
    && !detail.config.requirements.length && !detail.config.requestText && !detail.config.readingInput && !detail.config.readingOutput
    && !detail.config.trainingModel && detail.config.targetCount === null && detail.config.candidateLimit === null
    && !detail.history.some(({ confirmation_id }) => confirmation_id)
    && !state.dirty ? { material, source } : null;
}

function input(path, value, { type = 'text', min, max, step, placeholder, locked = false } = {}) {
  return `<input type="${type}" value="${h(value)}" data-config="${path}"${min == null ? '' : ` min="${min}"`}
    ${max == null ? '' : ` max="${max}"`}${step == null ? '' : ` step="${step}"`}
    ${placeholder ? ` placeholder="${h(placeholder)}"` : ''}${disabled(locked)}>`;
}

function textarea(path, value, locked, rows = 2) {
  return `<textarea data-config="${path}" rows="${rows}"${disabled(locked)}>${h(value)}</textarea>`;
}

function readingForm(state, config, locked) {
  return `<article class="surface">
    <div class="panel-heading"><h3>读片要求</h3>
      ${state.detail.confirmation && locked ? action('编辑需求', 'edit-config', { unavailable: state.busy }) : ''}
    </div>
    <div class="split">
      ${field('自然语言读片需求', textarea('requestText', config.requestText, locked, 3), 'span-all')}
      ${field('读片输入', textarea('readingInput', config.readingInput, locked))}
      ${field('读片输出与配文规范', textarea('readingOutput', config.readingOutput, locked))}
      ${field('下游目标模型', input('trainingModel', config.trainingModel, { locked, placeholder: '如已指定，填写模型或架构' }), 'span-all')}
      ${field('目标交付数量', input('targetCount', config.targetCount, { type: 'number', min: 1, step: 1, locked }))}
      ${field('累计候选上限', input('candidateLimit', config.candidateLimit, { type: 'number', min: 1, step: 1, locked }))}
    </div>
    ${locked ? '' : `<div class="actions">
      ${action('按需求起草指标', 'proposal', { unavailable: state.busy })}
    </div>`}
  </article>`;
}

function publicDraft(state) {
  const preparation = publicPreparation(state);
  if (!preparation) return '';
  const { material } = preparation;
  const { targetCount, candidateLimit, lower, upper } = material.draftDefaults;
  return `<article class="surface accent">
    <div class="panel-heading"><div><h3>公开案例草稿</h3><p class="small muted">${h(material.label)} · 目标 ${h(targetCount)} 对 · 候选上限 ${h(candidateLimit)} · 长径 ${h(lower.toFixed(2))}–${h(upper.toFixed(2))} mm</p></div>
      ${action('载入公开案例草稿', 'prepare', { primary: true, unavailable: state.busy })}
    </div>
    <p class="detail-meta">论文原句作为报告字段背景，数值区间采用此研究任务的设定。</p>
  </article>`;
}

function sourceLabel(source) {
  return source?.sourceType === 'literature' ? '论文' : source?.sourceType === 'doctor' ? '医生描述' : '操作者要求';
}

function sourcesPanel(state, config, locked) {
  const { tendencies, background } = state.detail;
  const renderSource = (row) => {
    const i = config.tendencyDecisions.findIndex(({ tendencyId }) => tendencyId === row.id);
    const decision = config.tendencyDecisions[i];
    const rewrite = row.locationSuggestion?.status === 'proposed' && row.locationSuggestion.suggestedText;
    return `<div class="compact-group stack-tight">
      <div class="row">${pill(sourceLabel(row))}<span class="detail-meta break">${h(referenceText(row))}</span></div>
      ${quote(row.originalText)}
      <label class="check">
        <input type="checkbox" data-config="tendencyDecisions.${i}.selected" data-config-render${checked(decision?.selected)}${disabled(locked || i < 0)}>
        <span>本版采用这条倾向</span>
      </label>
      ${rewrite ? `<label class="check"><input type="checkbox" data-config="tendencyDecisions.${i}.applyRewrite"${checked(decision?.applyRewrite)}${disabled(locked || i < 0)}>
        <span>采用定位改写 · ${h(rewrite)}</span></label>` : ''}
    </div>`;
  };
  const manual = details('添加医生或操作者原句', 'manual-source', `<form class="stack-tight" data-submit="manual-source">
    <div class="split">
      ${field('来源类型', `<select name="sourceType">${option('user', '操作者', state.manualSource.sourceType)}${option('doctor', '医生', state.manualSource.sourceType)}</select>`)}
      ${field('出处与定位', `<input name="sourceRef" required placeholder="如病例读片记录及日期" value="${h(state.manualSource.sourceRef)}">`)}
      ${field('来源原句', `<textarea name="text" required>${h(state.manualSource.text)}</textarea>`, 'span-all')}
    </div>
    <div class="actions">${submit('保存来源原句', { unavailable: state.busy })}</div>
  </form>`);
  const backgroundHtml = background.length ? details(`论文背景（${background.length} 条）`, 'source-background',
    `<div class="stack-tight">${background.map((row) => `<p class="detail-meta">${h(referenceText(row) || '文献背景')}</p>${quote(row.originalText)}`).join('')}</div>`) : '';
  return `<article class="surface stack">
    <div class="panel-heading"><h3>倾向与来源</h3>${stageAction('查看论文来源', 't1')}</div>
    ${tendencies.length ? tendencies.map(renderSource).join('') : '<p class="small muted">还没有可采用的倾向。添加带出处的原句，或从 T1 导入保留包。</p>'}
    ${backgroundHtml}${locked ? '' : manual}
  </article>`;
}

function requirementsPanel(state, config, locked) {
  const { tendencies } = state.detail;
  const fields = config.requirements.map((row, index) => {
    const path = `requirements.${index}`;
    const numeric = (key, min, max) => input(`${path}.${key}`, row[key], { type: 'number', step: 'any', min, max, locked });
    const types = Object.entries(requirementKinds).map(([value, label]) => option(value, label, row.kind)).join('');
    const tendencyChoices = option('', '选择原句', row.tendencyId ?? '') + tendencies.map((item) =>
      option(item.id, `${sourceLabel(item)} · ${item.originalText.slice(0, 65)}`, row.tendencyId)).join('');
    const kindFields = {
      measurement_range: `${field('测量指标', input(`${path}.metric`, row.metric, { locked, placeholder: 'max_axial_diameter' }))}
        ${field('单位', input(`${path}.unit`, row.unit, { locked, placeholder: 'mm' }))}
        ${field('下限', numeric('lower'))}${field('上限', numeric('upper'))}`,
      batch_share: `${field('入选占比（0–1）', numeric('targetShare', 0, 1))}${field('容差（0–1）', numeric('tolerance', 0, 1))}
        ${field('比较方式', `<select data-config="${path}.comparator"${disabled(locked)}>${option('', '选择比较方式', row.comparator ?? '')}
          ${option('eq', '等于', row.comparator)}${option('ge', '至少', row.comparator)}${option('le', '至多', row.comparator)}</select>`)}`,
      preserve_finding: field('判读口径', textarea(`${path}.criterion`, row.criterion, locked), 'span-all'),
      strengthen_finding: field('判读口径', textarea(`${path}.criterion`, row.criterion, locked), 'span-all'),
      clarify: field('待澄清项', textarea(`${path}.criterion`, row.criterion, locked), 'span-all'),
    };
    return `<div class="compact-group stack-tight">
      <div class="split">
        ${field('指标名称', input(`${path}.label`, row.label, { locked }))}
        ${field('指标类型', `<select data-config="${path}.kind" data-config-render${disabled(locked)}>${types}</select>`)}
        ${field('绑定倾向', `<select data-config="${path}.tendencyId"${disabled(locked)}>${tendencyChoices}</select>`, 'span-all')}
        ${kindFields[row.kind] ?? ''}
      </div>
      ${locked ? '' : `<div class="actions">${action('移除此指标', 'remove-requirement', { value: index, ghost: true, unavailable: state.busy })}</div>`}
    </div>`;
  }).join('');
  const conflicts = (state.detail.proposalConflicts ?? []).map((item) => `<div class="compact-group stack-tight">
    <strong class="small">${h(item.current?.label ?? item.proposed?.label ?? item.key)}</strong>
    ${facts([['当前值', printable(item.current)], ['建议值', printable(item.proposed)]])}
    <div class="actions">${action('采用建议', 'adopt-proposal', { value: item.id, unavailable: locked || state.busy })}
      ${action('保留当前值', 'keep-proposal', { value: item.id, unavailable: locked || state.busy })}</div>
  </div>`).join('');
  return `<article class="surface stack">
    <div class="panel-heading"><h3>可核验指标</h3>${locked ? '' : action('添加指标', 'add-requirement', { unavailable: state.busy })}</div>
    ${fields || '<p class="small muted">添加定量范围或判读口径，也可以先按自然语言需求起草。</p>'}
    ${conflicts}${diagnosticList(state.detail.proposalDiagnostics)}
  </article>`;
}

function findingLabel(finding) {
  const label = { present: '已观察到', absent: '未观察到', uncertain: '不确定' }[finding.status] ?? finding.status;
  return `${finding.key} · ${label}${finding.basis ? ` · ${finding.basis}` : ''}`;
}

export function materialBindingChoices(state, index) {
  const material = state.intake?.materials?.find((item) => item.available && item.id === state.materialId);
  const references = material?.references ?? [];
  const row = state.bindings[index] ?? {};
  const reference = references.find(({ id }) => id === row.referenceId) ?? references[0];
  const lesions = reference?.lesions ?? [];
  const lesion = lesions.find(({ id }) => id === row.lesionId) ?? lesions[0];
  const findings = lesion?.findings ?? [];
  const finding = findings.find(({ key }) => key === row.findingKey) ?? findings[0];
  const tendencies = state.draft.config.tendencyDecisions.filter(({ selected }) => selected).map(({ tendencyId }) =>
    state.detail.tendencies.find(({ id }) => id === tendencyId)).filter(Boolean);
  const tendency = tendencies.find(({ id }) => id === row.tendencyId) ?? tendencies[index] ?? tendencies[0];
  return { references, reference, lesions, lesion, findings, finding, tendencies, tendency };
}

function referencesPanel(state, config, locked) {
  const materials = state.intake?.materials ?? [];
  const material = materials.find((item) => item.id === state.materialId);
  const referenceHtml = config.references.map((item) => details(
    item.id, `reference-${item.id}`, facts([
      ['原图', item.imageRef], ['标注', item.annotationRef], ['病灶', item.lesionRef],
      ['模态与范围', [item.modality, item.scope].filter(Boolean).join(' · ')],
      ['像素间距', item.pixelSpacingMm ? `${item.pixelSpacingMm.join(' × ')} mm` : ''],
      ['已关联倾向', item.applicableTendencyIds?.length], ['SHA-256', item.npzSha256],
    ]),
  )).join('');
  const bindings = state.bindings.map((_row, index) => {
    const { references, reference, lesions, lesion, findings, finding, tendencies, tendency } = materialBindingChoices(state, index);
    const choice = (key, label, choices) => field(label, `<select data-change="binding" data-binding-index="${index}" data-binding-key="${key}" required${disabled(state.busy)}>
      ${choices || option('', '暂无可选项目', '', true)}
    </select>`);
    return `<div class="compact-group stack-tight"><div class="split">
      ${choice('referenceId', '参考图', references.map((item) => option(item.id, item.id, reference?.id)).join(''))}
      ${choice('lesionId', '目标病灶', lesions.map((item) => option(item.id, item.id, lesion?.id)).join(''))}
      ${choice('findingKey', '已登记观察', findings.map((item) => option(item.key, findingLabel(item), finding?.key)).join(''))}
      ${choice('tendencyId', '采用的倾向', tendencies.map((item) => option(item.id, item.originalText.slice(0, 70), tendency?.id)).join(''))}
      </div>
      ${state.bindings.length > 1 ? `<div class="actions">${action('移除这条绑定', 'remove-binding', { value: index, ghost: true, unavailable: state.busy })}</div>` : ''}
    </div>`;
  }).join('');
  const current = materialBindingChoices(state, 0);
  const canBind = material?.available && current.reference && current.finding && current.tendency;
  const configuredMaterial = field('素材清单', `<select data-change="material"${disabled(state.busy)}>
    ${materialOptions(materials, state.materialId)}</select>`);
  const input = details('绑定素材、病灶与倾向', 'bind-material', `<form class="stack-tight" data-submit="bind-material">
    ${configuredMaterial}
    ${material ? bindings : ''}
    <div class="actions">
      ${submit('保存素材绑定', { primary: true, unavailable: !canBind || state.busy })}
      ${action('添加一条绑定', 'add-binding', { ghost: true, unavailable: !canBind || state.busy })}
    </div>
    ${!canBind ? '<p class="small muted">需要登记的素材与观察，以及本版选用的来源倾向。</p>' : ''}
  </form>`);
  return `<article class="surface stack-tight">
    <div class="panel-heading"><h3>影像与病灶定位</h3></div>
    ${referenceHtml || '<p class="small muted">本版没有影像定位。可将登记的参考图、标注和病灶绑定到选中的倾向。</p>'}
    ${locked ? '' : input}
  </article>`;
}

function printable(value) {
  if (value == null) return '—';
  if (typeof value === 'string') return augmentation[value] ?? value;
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

function defaultsPanel(state, config, locked) {
  const rows = config.defaults.map((item) => {
    const edited = state.draft.defaultEdits[item.id];
    const decision = edited?.status ?? item.status;
    const current = edited?.value ?? item.confirmedValue ?? item.value;
    const decisionField = field(`${item.label} · 处理方式`, `<select data-default-status="${h(item.id)}"${disabled(locked)}>
      ${option('pending', '待处理', decision)}${option('accepted', '接受建议值', decision)}${option('overridden', '使用自定义值', decision)}
    </select>`);
    const override = item.field === 'augmentationMode'
      ? `<select data-default-value="${h(item.id)}"${disabled(locked)}>
        ${Object.entries(augmentation).map(([key, label]) => option(key, label, current)).join('')}</select>`
      : `<input type="${typeof item.value === 'number' ? 'number' : 'text'}" step="any" data-default-value="${h(item.id)}" value="${h(current)}"${disabled(locked)}>`;
    return `<div class="compact-group stack-tight">
      <div class="row"><strong class="small">${h(item.label)}</strong><span class="detail-meta">建议值 ${h(printable(item.value))}</span></div>
      ${decisionField}
      ${decision === 'overridden' ? field(`${item.label} · 自定义值`, override) : ''}
    </div>`;
  }).join('');
  return `<article class="surface stack-tight"><div class="panel-heading"><h3>默认值确认</h3></div>
    ${rows}
  </article>`;
}

function feedbackPanel(state, config, locked) {
  if (!state.detail.feedback?.length) return '';
  const sections = state.detail.feedback.map((row) => {
    const index = config.feedbackResolutions.findIndex(({ feedbackId }) => feedbackId === row.id);
    const current = config.feedbackResolutions[index]?.text;
    return `<div class="compact-group stack-tight">
      <p class="small">${h(row.difference)}</p>${quote(row.original_text)}
      ${facts([['原候选', row.candidate_ref], ['规则版本', row.reviewed_binding?.rules_version]])}
      ${index >= 0 ? field('规则差异处理说明', textarea(`feedbackResolutions.${index}.text`, current, locked)) : ''}
    </div>`;
  }).join('');
  return `<article class="surface stack"><h3>T4 规则退回</h3>${sections}</article>`;
}

function confirmPanel(state, locked) {
  const { detail, run } = state;
  if (detail.confirmation && locked) {
    const current = run?.config_revision === detail.revision ? run : null;
    const valid = current?.status === 'completed' && current?.result?.modelValid;
    const retry = current && current.status !== 'running' && !valid;
    const handoff = valid ? `/api/tasks/${enc(detail.task.id)}/handoffs/${enc(current.id)}?purpose=${current.purpose === 'preflight' ? 'preflight' : 'review'}` : '';
    return `<article class="surface confirm-card">
      <div class="row"><h3>确认与建模</h3>${pill('已确认', 'positive')}</div>
      ${facts([
        ['已确认修订', `第 ${detail.revision} 版`], ['确认人', detail.confirmation.actor],
        ['确认时间', formattedDate(detail.confirmation.confirmed_at)],
      ])}
      ${current ? `<div class="row">${statusPill(current.status)}${current.status === 'completed' && !valid ? pill('模型校验未通过', 'warning') : ''}</div>` : ''}
      ${diagnosticList(current?.diagnostic ? [current.diagnostic] : current?.result?.diagnostics)}
      ${valid ? `<div class="stack-tight">
        ${current.purpose === 'modeling' ? stageAction('去运行增广', 't3', true) : ''}
        ${download('下载同版交接包', handoff)}
        ${current.binding ? details('查看模型与规则版本', 'model-versions', facts([
          ['建模运行', current.id], ['模型版本', current.binding.model_version], ['核验规则版本', current.binding.rules_version],
          ['来源版本', current.binding.evidence_version], ['确认配置摘要', current.binding.config_digest],
        ])) : ''}
      </div>` : action(current?.status === 'running' ? '正在建模' : retry ? '重试建模' : detail.task.mode === 'fixture' ? '运行工程预检' : '开始建模', 'model', {
        primary: true, unavailable: state.busy || current?.status === 'running',
      })}
    </article>`;
  }
  return `<form class="surface confirm-card" data-submit="confirm">
    <div class="row"><h3>确认本版需求</h3>${pill(`修订 ${detail.revision}`)}</div>
    <p class="small muted" id="draft-status">${state.dirty ? '有未保存的修改。' : '当前草稿已保存。'}</p>
    ${detail.issues.length ? diagnosticList(detail.issues) : ''}
    ${action('保存草稿', 'save', { unavailable: state.busy })}
    ${field('确认人（可选）', `<input name="actor" type="text" value="${h(state.actor)}" autocomplete="off">`)}
    <label class="check"><input type="checkbox" name="acknowledge" data-change="acknowledge"${disabled(state.busy || state.dirty || detail.issues.length || detail.confirmation)}${checked(state.acknowledged)}>
      <span>我已核对本版读片要求、来源及默认值决定。</span></label>
    <button type="submit" class="button primary" id="confirm-button"${disabled(
      state.busy || state.dirty || Boolean(detail.issues.length) || !state.acknowledged || detail.confirmation,
    )}>确认此版本</button>
  </form>`;
}

export function renderModel(state) {
  const detail = state.detail;
  if (!detail) return `${sectionHead('t2')}<article class="surface"><h3>建立研究任务</h3>
    <p class="muted small">新建任务后录入需求、倾向原句和参考影像。</p>
    <div class="actions">${action('新建研究任务', 'new', { primary: true })}${action('恢复任务', 'tasks')}</div>
  </article>`;
  const { config } = state.draft;
  const locked = state.busy || Boolean(detail.confirmation && !state.editing);
  return `${sectionHead('t2')}
    <div class="stage-grid">
      <div class="stack">
        ${publicDraft(state)}${readingForm(state, config, locked)}${sourcesPanel(state, config, locked)}
        ${referencesPanel(state, config, locked)}${requirementsPanel(state, config, locked)}
        ${defaultsPanel(state, config, locked)}${feedbackPanel(state, config, locked)}
      </div>
      <aside class="stack sticky-panel">${confirmPanel(state, locked)}</aside>
    </div>`;
}
