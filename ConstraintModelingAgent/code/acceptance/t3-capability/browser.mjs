import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const button = (page, name) => page.getByRole('button', { name, exact: true });
const link = (page, name) => page.getByRole('link', { name, exact: true });
const tab = (page, name) => page.getByRole('tab', { name, exact: true });
const choose = '选择 T3 报告';
const send = '导入所选报告';
const details = 'T3 报告与覆盖明细';
const dispatch = '下载生成派发包';
const openHandoff = (origin, run, revision = '') => `${origin}/?task=${run.task_id}&tab=handoff${revision ? `&revision=${revision}` : ''}`;

async function withBrowser(origin, prefix, exercise) {
  const requireBrowser = createRequire(join(resolve(prefix), 'package.json'));
  const { chromium } = requireBrowser('playwright-core');
  const runtime = await import(pathToFileURL(requireBrowser.resolve('@sparticuz/chromium')));
  const browser = await chromium.launch({ executablePath: await runtime.default.executablePath(), args: runtime.default.args, headless: true });
  try {
    const context = await browser.newContext({ locale: 'zh-CN', viewport: { width: 1440, height: 1000 }, acceptDownloads: true, reducedMotion: 'reduce' });
    const errors = [];
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.origin === origin) return route.continue();
      errors.push(`Unexpected browser request: ${url.origin}`);
      return route.abort();
    });
    const page = await context.newPage();
    page.setDefaultTimeout(10_000);
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', message => {
      if (message.type() === 'error' && /content security policy/iu.test(message.text())) errors.push(message.text());
    });
    const result = await exercise(page, { chromium: browser.version(), playwrightCore: requireBrowser('playwright-core/package.json').version });
    assert.deepEqual(errors, []);
    return result;
  } finally {
    await browser.close();
  }
}

async function pickReport(page, report) {
  const [file] = await Promise.all([page.waitForEvent('filechooser'), button(page, choose).click()]);
  await file.setFiles(report.path);
  assert.equal(await button(page, send).isEnabled(), true);
}

function sendReport(page, run, report) {
  const url = `/api/tasks/${run.task_id}/runs/${run.id}/capability-reports`;
  return Promise.all([page.waitForResponse(response => response.request().method() === 'POST' && new URL(response.url()).pathname === url), button(page, send).click()])
    .then(([response]) => {
      assert.deepEqual(response.request().postDataBuffer(), report.bytes);
      return response;
    });
}

async function download(page, target) {
  const [event] = await Promise.all([page.waitForEvent('download'), target.click()]);
  return readFile(await event.path());
}

async function checkDetails(page) {
  const opener = button(page, details);
  await opener.scrollIntoViewIfNeeded();
  const dialog = page.getByRole('dialog', { name: details, exact: true });
  const shell = page.locator('.t2-content');
  const before = await shell.boundingBox();
  const trigger = await opener.boundingBox();
  await opener.press('Enter');
  await dialog.waitFor();
  assert.deepEqual(await opener.boundingBox(), trigger);
  assert.deepEqual(await shell.boundingBox(), before);
  const bounds = await dialog.boundingBox();
  const viewport = page.viewportSize();
  assert.ok(bounds.y >= 0 && bounds.y + bounds.height <= viewport.height);
  assert.ok(bounds.x >= 0 && bounds.x + bounds.width <= viewport.width);
  assert.ok(await dialog.evaluate(element => element.contains(document.activeElement)));
  await page.keyboard.press('Tab');
  const content = dialog.locator('.t2-notes-content');
  assert.ok(await content.evaluate(element => element === document.activeElement && element.scrollHeight > element.clientHeight));
  await page.keyboard.press('PageDown');
  await page.waitForFunction(() => document.activeElement.scrollTop > 0);
  await page.keyboard.press('Escape');
  await dialog.waitFor({ state: 'hidden' });
  assert.ok(await opener.evaluate(element => element === document.activeElement));
  await opener.click();
  await dialog.waitFor();
  await page.mouse.click(2, 2);
  await dialog.waitFor({ state: 'hidden' });
  assert.ok(await opener.evaluate(element => element === document.activeElement));
  assert.deepEqual(await shell.boundingBox(), before);
  return { width: bounds.width, height: bounds.height, internalKeyboardScroll: true, focusReturned: true };
}

async function updateDigest(page, item, value) {
  await page.getByRole('textbox', { name: '参考切片 NPZ 的 SHA-256（可选）', exact: true }).fill(value);
  const [response] = await Promise.all([
    page.waitForResponse(result => result.request().method() === 'PUT' && new URL(result.url()).pathname === item.path),
    button(page, '保存配置').click(),
  ]);
  return response;
}

export async function verifyCapabilityBrowser(origin, prefix, { engineering, publicTest }) {
  return withBrowser(origin, prefix, async (page, versions) => {
    await page.goto(openHandoff(origin, engineering.run));
    await page.getByText('工程试算', { exact: true }).waitFor();
    await page.getByText('定性征象仍待 T4 独立复核。', { exact: true }).waitFor();
    assert.equal(await link(page, dispatch).count(), 0);
    const { run, other, report } = publicTest;
    await page.goto(openHandoff(origin, run));
    const runPicker = page.getByRole('combobox', { name: '选择运行', exact: true });
    await runPicker.selectOption(run.id);
    const missing = page.getByText('已覆盖 0/1 个倾向与参考图组合，缺 1 个。', { exact: true });
    await missing.waitFor();
    assert.equal(await link(page, dispatch).count(), 0);
    await pickReport(page, report);
    await runPicker.selectOption(other.id);
    await page.getByText('待导入 T3 报告', { exact: true }).waitFor();
    assert.equal(await button(page, send).isDisabled(), true);
    await pickReport(page, report);
    const wrong = await sendReport(page, other, report);
    assert.equal(wrong.status(), 422);
    await page.getByText('报告中的源包 SHA-256 与本次运行的原始交接包不符。', { exact: true }).waitFor();
    await runPicker.selectOption(run.id);
    await missing.waitFor();
    assert.equal(await button(page, send).isDisabled(), true);
    await pickReport(page, report);
    const taskRows = page.locator('.t2-task-list .t2-task-row');
    await taskRows.filter({ hasText: `#${engineering.run.task_id.slice(0, 8)}` }).click();
    await page.waitForURL(url => url.searchParams.get('task') === engineering.run.task_id);
    await tab(page, '模型与交接').click();
    await page.getByText('工程试算', { exact: true }).waitFor();
    assert.equal(await button(page, send).isDisabled(), true);
    await taskRows.filter({ hasText: publicTest.taskType }).click();
    await page.waitForURL(url => url.searchParams.get('task') === run.task_id);
    await tab(page, '模型与交接').click();
    await runPicker.selectOption(run.id);
    await missing.waitFor();
    assert.equal(await button(page, send).isDisabled(), true);
    await pickReport(page, report);
    await tab(page, '需求配置').click();
    await tab(page, '模型与交接').click();
    assert.equal(await button(page, send).isDisabled(), true);
    await pickReport(page, report);
    const accepted = await sendReport(page, run, report);
    assert.equal(accepted.status(), 200);
    await page.getByText('实测覆盖通过', { exact: true }).waitFor();
    const original = page.getByText('方法能力', { exact: true }).locator('..').getByText('待验证', { exact: true });
    await original.waitFor();
    const dispatchBytes = await download(page, link(page, dispatch));
    await button(page, details).click();
    const detail = page.getByRole('dialog', { name: details, exact: true });
    const reportRow = detail.getByRole('listitem').filter({ has: page.getByRole('heading', { name: '实测覆盖通过', exact: true }) });
    assert.deepEqual(await download(page, link(reportRow, '下载原始报告')), report.bytes);
    assert.deepEqual(await download(page, link(reportRow, '下载对应源包')), publicTest.source.bytes);
    await page.keyboard.press('Escape');
    await detail.waitFor({ state: 'hidden' });
    await page.getByRole('combobox', { name: '语言', exact: true }).selectOption('en');
    await page.getByText('Probe coverage passed', { exact: true }).waitFor();
    await button(page, 'T3 reports and coverage details').waitFor();
    await page.getByRole('combobox', { name: 'Language', exact: true }).selectOption('zh-TW');
    await page.getByText('實測涵蓋通過', { exact: true }).waitFor();
    await button(page, 'T3 報告與涵蓋明細').waitFor();
    await page.getByRole('combobox', { name: '語言', exact: true }).selectOption('zh-CN');
    await page.getByText('实测覆盖通过', { exact: true }).waitFor();
    const desktopDetails = await checkDetails(page);
    await page.setViewportSize({ width: 390, height: 844 });
    const mobileDetails = await checkDetails(page);
    await tab(page, '来源与参考').click();
    const invalid = await updateDigest(page, publicTest, 'invalid-hash');
    assert.equal(invalid.status(), 422);
    await tab(page, '模型与交接').click();
    await page.getByText('请先处理未保存的修改，并为当前确认版选择对应运行。', { exact: true }).waitFor();
    assert.equal(await button(page, choose).count(), 0);
    assert.equal(await link(page, dispatch).count(), 0);
    return { dispatchBytes, checks: { ...versions, engineeringPendingT4: true, insufficientCoverageVisible: true, wrongRunRejected: true,
      selectedFileClearedAcrossRunsTasksAndTabs: true, originalReportBytesPreserved: true, draftBlocksImportAndDispatch: true,
      optionalNpzDigestChecked: true, locales: ['zh-CN', 'en', 'zh-TW'], desktopDetails, mobileDetails } };
  });
}

export async function verifyHistoricalBrowser(origin, prefix, item) {
  return withBrowser(origin, prefix, async page => {
    await page.goto(openHandoff(origin, item.run));
    await tab(page, '来源与参考').click();
    const saved = await updateDigest(page, item, item.sliceHash.toUpperCase());
    assert.equal(saved.status(), 200);
    const updated = await (await page.request.get(origin + item.path)).json();
    assert.ok(updated.revision > item.run.config_revision);
    assert.equal(updated.config.references[0].npzSha256, item.sliceHash);
    await page.goto(openHandoff(origin, item.run, item.run.config_revision));
    await button(page, '返回当前修订').waitFor();
    await page.getByRole('combobox', { name: '选择运行', exact: true }).selectOption(item.run.id);
    await button(page, details).waitFor();
    assert.equal(await button(page, choose).count(), 0);
    assert.equal(await link(page, dispatch).count(), 0);
    assert.deepEqual(await download(page, link(page, '下载同版交接包')), item.source.bytes);
    await button(page, details).click();
    const historical = page.getByRole('dialog', { name: details, exact: true });
    const reportRow = historical.getByRole('listitem').filter({ has: page.getByRole('heading', { name: '实测覆盖通过', exact: true }) });
    assert.deepEqual(await download(page, link(reportRow, '下载原始报告')), item.report.bytes);
    return { reviewAndReportDownloadUnchanged: true, importAndDispatchAbsent: true, npzDigestNormalizedOnNewRevision: true };
  });
}
