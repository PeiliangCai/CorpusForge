const escapes = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

export const h = (value) => String(value ?? '').replace(/[&<>"']/gu, (character) => escapes[character]);
export const enc = (value) => encodeURIComponent(value);
export const checked = (value) => value ? ' checked' : '';
export const disabled = (value) => value ? ' disabled' : '';
export const selected = (left, right) => left === right ? ' selected' : '';

export const stages = {
  t1: { name: '论文与来源', short: '论文来源', description: '选择论文原句、抽取论文，或导入已有 T1 保留包。' },
  t2: { name: '需求与建模', short: '需求建模', description: '核对选择的倾向、读片规范、影像素材和本版默认值。' },
  t3: { name: '能力与增广', short: '能力增广', description: '用已确认的模型与影像素材试算，满足能力条件后生成候选。' },
  t4: { name: '筛选与配文', short: '筛选配文', description: '查看逐轮筛选、候选切片及采用的读片配文。' },
  t5: { name: '验收与交付', short: '验收交付', description: '查看最终验收结果，并下载同一批次的资料。' },
};

export const statuses = {
  waiting: ['未就绪', 'neutral'],
  idle: ['未开始', 'neutral'],
  queued: ['排队中', 'active'],
  created: ['已排队', 'active'],
  running: ['运行中', 'active'],
  parsing: ['解析中', 'active'],
  extracting: ['抽取中', 'active'],
  reconciling: ['汇总中', 'active'],
  finalizing: ['整理结果', 'active'],
  reviewing: ['核验中', 'active'],
  completed: ['已完成', 'positive'],
  delivered: ['已交付', 'positive'],
  passed: ['筛选通过', 'positive'],
  excluded: ['已排除', 'neutral'],
  kept: ['已保留', 'positive'],
  rejected: ['已排除', 'neutral'],
  partial: ['部分完成', 'warning'],
  partial_delivery: ['部分交付', 'warning'],
  pending_review: ['待独立复核', 'warning'],
  independent_review_required: ['待独立复核', 'warning'],
  rule_gap: ['发现规则缺项', 'warning'],
  waiting_confirmation: ['待确认修订', 'warning'],
  rule_recheck_completed: ['新版规则已复核', 'positive'],
  capability_incomplete: ['能力未满足', 'warning'],
  engineering_only: ['工程试算结束', 'warning'],
  unsupported_reading_output: ['配文格式暂不支持', 'warning'],
  batch_already_bound: ['批次已登记', 'warning'],
  batch_evidence_missing: ['批次证据缺失', 'danger'],
  unsupported: ['能力未满足', 'warning'],
  blocked: ['未能继续', 'warning'],
  failed: ['运行失败', 'danger'],
  stopped: ['已停止', 'warning'],
  interrupted: ['运行中断', 'danger'],
  cancelled: ['已取消', 'neutral'],
  verified: ['核验通过', 'positive'],
  noncompliant: ['规则未通过', 'warning'],
  no_change: ['原样候选', 'warning'],
  content_duplicate: ['内容重复', 'warning'],
  returned: ['已退回', 'warning'],
  needs_review: ['待复核', 'warning'],
};

export function status(value) {
  return statuses[value] ?? [value || '未就绪', 'neutral'];
}

export function pill(label, tone = 'neutral') {
  return `<span class="pill" data-tone="${h(tone)}">${h(label)}</span>`;
}

export function statusPill(value) {
  return pill(...status(value));
}

export function action(label, name, { primary = false, ghost = false, value, unavailable = false } = {}) {
  return `<button type="button" class="button${primary ? ' primary' : ''}${ghost ? ' ghost' : ''}" data-action="${h(name)}" ${value == null ? '' : `data-value="${h(value)}"`}${disabled(unavailable)}>${h(label)}</button>`;
}

export function submit(label, { primary = false, unavailable = false } = {}) {
  return `<button type="submit" class="button${primary ? ' primary' : ''}"${disabled(unavailable)}>${h(label)}</button>`;
}

export function stageAction(label, stage, primary = false) {
  return action(label, 'stage', { primary, value: stage });
}

export function localUrl(value) {
  return typeof value === 'string' && /^\/(?![\/\\])[\w./%?=&-]+$/u.test(value) ? h(value) : '';
}

export function download(label, url, primary = false) {
  const href = localUrl(url);
  if (!href) return '';
  return `<a class="button${primary ? ' primary' : ''}" href="${href}" download>${h(label)}</a>`;
}

export function fileControl(label, change, accept, unavailable = false) {
  return `<label class="file-button"><span class="button" aria-hidden="true">${h(label)}</span>
    <input type="file" aria-label="${h(label)}" accept="${h(accept)}" data-change="${h(change)}"${disabled(unavailable)}></label>`;
}

export function field(label, control, className = '') {
  return `<label class="field ${className}"><span>${h(label)}</span>${control}</label>`;
}

export function option(value, label, current, unavailable = false) {
  return `<option value="${h(value)}"${selected(value, current)}${disabled(unavailable)}>${h(label)}</option>`;
}

export function sectionHead(stage, actionMarkup = '') {
  const { name, description } = stages[stage];
  return `<header class="stage-head">
    <div><div class="stage-heading"><span class="stage-num">${stage.toUpperCase()}</span><h2 id="stage-title">${name}</h2></div>
    <p>${description}</p></div>${actionMarkup}
  </header>`;
}

export function details(label, key, content, open = false) {
  return `<details class="disclosure" data-disclosure="${h(key)}"${open ? ' open' : ''}>
    <summary>${h(label)}</summary><div>${content}</div></details>`;
}

export function facts(rows) {
  const visible = rows.filter(([, value]) => value !== undefined && value !== null && value !== '');
  if (!visible.length) return '';
  return `<dl class="facts">${visible.map(([label, value]) => `<div><dt>${h(label)}</dt><dd>${h(value)}</dd></div>`).join('')}</dl>`;
}

export function diagnosticList(list = []) {
  if (!list.length) return '';
  return `<ul class="diagnostics">${list.map((row) => `<li>${h(row.message ?? row.detail ?? row.code ?? row)}</li>`).join('')}</ul>`;
}

export function raw(value) {
  return `<pre class="raw-json">${h(JSON.stringify(value, null, 2))}</pre>`;
}

export function referenceText(source) {
  const ref = source?.sourceRef ?? source?.reference;
  if (typeof ref === 'string') return ref;
  if (!ref) return '';
  return [
    ref.title ?? ref.locator ?? ref.documentId ?? ref.document_id,
    ref.physicalPage ? `PDF 第 ${ref.physicalPage} 页` : '',
    ref.citation?.doi ? `DOI ${ref.citation.doi}` : ref.doi ? `DOI ${ref.doi}` : '',
  ].filter(Boolean).join(' · ');
}

export function quote(text, className = '') {
  return `<blockquote class="quote ${className}">${h(text)}</blockquote>`;
}

export function hint(text, tone = 'neutral') {
  return `<div class="hint" data-tone="${tone}">${h(text)}</div>`;
}

export function materialOptions(materials, value) {
  return option('', '选择已登记素材', value) + materials.map((item) =>
    option(item.id, item.available ? item.label : `${item.label}（不可用）`, value, !item.available)).join('');
}

export function formattedDate(value) {
  if (!value) return '';
  const date = new Date(value);
  if (!Number.isFinite(date.valueOf())) return value;
  return date.toLocaleString('zh-CN', { dateStyle: 'short', timeStyle: 'short' });
}
