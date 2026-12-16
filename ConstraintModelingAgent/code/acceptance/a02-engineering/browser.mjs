import assert from 'node:assert/strict';
import { mkdir, readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { makeRetainedFixture } from '../../fixtures/evidence/synthetic-package.mjs';
import { readHandoff } from '../../src/handoff.mjs';

const desktop = { width: 1440, height: 1000 };
const mobile = { width: 390, height: 844 };
const panels = {
  requirements: '需求配置', evidence: '来源与参考', handoff: '模型与交接',
  feedback: '退回与复核', history: '配置与运行历史',
};
const button = (page, name) => page.getByRole('button', { name, exact: true });
const tab = (page, name) => page.getByRole('tab', { name, exact: true });
const focusIsOn = (locator) => locator.evaluate((element) => element === document.activeElement);
const postResponse = (page, suffix) => page.waitForResponse((response) =>
  response.request().method() === 'POST' && new URL(response.url()).pathname.endsWith(suffix));

async function shellLayout(page) {
  const layout = await page.evaluate(() => {
    const selectors = {
      header: '.t2-topbar', workspace: '.t2-workspace-bar', tabs: '.t2-workbench .tabbar-scroll',
      main: '.t2-main', navigation: '.t2-navigation', content: '.t2-content',
    };
    const entries = Object.entries(selectors).map(([name, selector]) => {
      const element = document.querySelector(selector);
      if (!element) throw new Error(`工作台缺少 ${selector}`);
      const { x, y, width, height } = element.getBoundingClientRect();
      return [name, { x, y, width, height }];
    });
    const viewport = { width: innerWidth, height: innerHeight, scrollWidth: document.documentElement.scrollWidth };
    const content = document.querySelector(selectors.content);
    return { viewport, ...Object.fromEntries(entries), contentOverflow: content.scrollWidth - content.clientWidth };
  });
  assert.equal(layout.viewport.scrollWidth, layout.viewport.width, '工作台页面出现水平溢出');
  assert.ok(layout.contentOverflow <= 0, '内容区出现水平溢出');
  return layout;
}

async function verifyTheme(page) {
  const opener = button(page, '主题');
  const menu = page.getByRole('menu');
  const pick = async (name, theme) => {
    await opener.press('Enter');
    await menu.getByRole('menuitemradio', { name, exact: true }).click();
    await menu.waitFor({ state: 'hidden' });
    await page.waitForFunction((value) => document.documentElement.dataset.theme === value, theme);
    assert.ok(await focusIsOn(opener), `选择${name}后未返回主题按钮`);
    return page.locator('.t2-topbar').evaluate((element) => getComputedStyle(element).backgroundColor);
  };
  await page.emulateMedia({ colorScheme: 'light' });
  const light = await pick('浅色', 'light');
  const dark = await pick('深色', 'dark');
  assert.notEqual(dark, light, '主题未应用到顶栏样式');
  await page.reload();
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  await pick('跟随系统', 'light');
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  await page.emulateMedia({ colorScheme: 'light' });
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  await opener.press('Enter');
  await menu.getByRole('menuitemradio', { name: '跟随系统', checked: true }).waitFor();
  await page.keyboard.press('Escape');
  await menu.waitFor({ state: 'hidden' });
  assert.ok(await focusIsOn(opener));
  return { light, dark, persisted: true, followsSystem: true };
}

async function verifyTaskCreation(page) {
  await page.getByRole('tab', { name: '创建任务', selected: true }).waitFor();
  const title = '工作台浏览器验收';
  const request = '工程验证用读片描述，保留已经标注的轮廓。';
  const requestField = page.getByRole('textbox', { name: '自然语言读片需求', exact: true });
  await page.getByRole('textbox', { name: '任务名称或类型', exact: true }).fill(title);
  await requestField.fill(request);
  const [response] = await Promise.all([postResponse(page, '/api/tasks'), button(page, '新建真实任务').click()]);
  assert.equal(response.status(), 201);
  const created = await response.json();
  assert.equal(created.task.mode, 'real');
  assert.equal(created.task.task_type, title);
  assert.equal(created.config.requestText, request);
  await page.getByRole('tab', { name: panels.requirements, selected: true }).waitFor();
  assert.equal(await requestField.inputValue(), request);
  await tab(page, '创建任务').click();
  return { title, request };
}

async function verifyLanguage(page) {
  const language = (name) => page.getByRole('combobox', { name, exact: true });
  await language('语言').selectOption('en');
  await page.getByRole('tab', { name: 'Requirements', selected: true }).waitFor();
  await page.reload();
  await page.getByRole('tab', { name: 'Requirements', selected: true }).waitFor();
  assert.equal(await language('Language').inputValue(), 'en');
  await language('Language').selectOption('zh-TW');
  await tab(page, '來源與參考').waitFor();
  await page.reload();
  await tab(page, '來源與參考').waitFor();
  await page.waitForFunction(() => document.documentElement.lang === 'zh-TW');
  assert.equal(await language('語言').inputValue(), 'zh-TW');
  await language('語言').selectOption('zh-CN');
  await page.getByRole('tab', { name: panels.requirements, selected: true }).waitFor();
}

async function verifyUnsubmittedDraft(page) {
  const input = page.getByRole('textbox', { name: '自然语言读片需求', exact: true });
  const initial = await input.inputValue();
  const unsaved = `${initial}\n工程验证临时草稿`;
  await input.fill(unsaved);
  await tab(page, panels.requirements).press('ArrowRight');
  const evidence = page.getByRole('tab', { name: panels.evidence, selected: true });
  await evidence.waitFor();
  assert.ok(await focusIsOn(evidence));
  await evidence.press('ArrowLeft');
  await page.getByRole('tab', { name: panels.requirements, selected: true }).waitFor();
  assert.equal(await input.inputValue(), unsaved);

  const tabs = page.getByRole('tab');
  const labels = () => tabs.evaluateAll((items) => items.map((item) => item.getAttribute('aria-label') ?? item.textContent.trim()));
  const names = await labels();
  for (const name of Object.values(panels)) assert.ok(names.includes(name));
  await tab(page, panels.handoff).dragTo(tab(page, panels.requirements), { targetPosition: { x: 4, y: 12 } });
  const reordered = await labels();
  assert.ok(reordered.indexOf(panels.handoff) < reordered.indexOf(panels.requirements));
  for (const name of names) {
    await button(page, `关闭 ${name}`).press('Enter');
    await tab(page, name).waitFor({ state: 'detached' });
  }
  assert.equal(await tabs.count(), 0);
  await button(page, panels.requirements).click();
  assert.equal(await input.inputValue(), unsaved);
  for (const name of Object.values(panels).slice(1)) {
    await button(page, '打开工作区标签').click();
    await page.getByRole('menuitem', { name, exact: true }).click();
    await tab(page, name).waitFor();
  }
  await tab(page, panels.requirements).click();
  await input.fill(initial);
}

async function verifyEvidenceImport(page) {
  await tab(page, panels.evidence).click();
  const filename = 'browser-engineering-retained.tar.gz';
  const [chooser] = await Promise.all([page.waitForEvent('filechooser'), button(page, '选择保留包').click()]);
  await chooser.setFiles({ name: filename, mimeType: 'application/gzip', buffer: makeRetainedFixture().archive() });
  const [response] = await Promise.all([postResponse(page, '/imports'), button(page, '导入所选保留包').click()]);
  assert.equal(response.status(), 200);
  const task = await response.json();
  const imported = task.tendencies.find(({ sourceType }) => sourceType === 'literature');
  assert.ok(imported);
  assert.equal(task.config.tendencyDecisions.find(({ tendencyId }) => tendencyId === imported.id).selected, false);
  const source = page.getByRole('list', { name: '倾向来源' }).getByRole('listitem').filter({ hasText: imported.originalText });
  const title = '出处、语境与证据状态';
  const opener = source.getByRole('button', { name: title, exact: true });
  const dialog = page.getByRole('dialog', { name: title, exact: true });
  return exerciseDialog(page, opener, dialog);
}

async function verifyMobileFields(page) {
  await tab(page, panels.requirements).click();
  const field = (role, name) => page.getByRole(role, { name, exact: true }).boundingBox();
  const [input, output, target, limit] = await Promise.all([
    field('textbox', '读片输入'), field('textbox', '读片输出'),
    field('spinbutton', '目标交付数量'), field('spinbutton', '累计候选上限'),
  ]);
  assert.equal(input.x, output.x);
  assert.equal(input.width, output.width);
  assert.ok(input.y < output.y);
  assert.equal(target.y, limit.y);
  assert.ok(target.x < limit.x);
}

async function verifyDesktopSidebar(page) {
  const before = await shellLayout(page);
  const separator = page.getByRole('separator', { name: '调整任务导航宽度' });
  await separator.press('ArrowRight');
  const widened = await shellLayout(page);
  assert.ok(widened.navigation.width > before.navigation.width);
  assert.ok(widened.main.width < before.main.width);
  await separator.press('ArrowLeft');
  assert.deepEqual(await shellLayout(page), before);
  const expand = button(page, '展开任务导航');
  const collapse = button(page, '收起任务导航');
  await collapse.press('Enter');
  await expand.waitFor();
  assert.ok(await focusIsOn(expand));
  const collapsed = await shellLayout(page);
  assert.ok(collapsed.navigation.width < before.navigation.width);
  assert.ok(collapsed.main.width > before.main.width);
  await expand.press('Enter');
  await collapse.waitFor();
  assert.ok(await focusIsOn(collapse));
  assert.deepEqual(await shellLayout(page), before);
  return { expanded: before, collapsed };
}

async function exerciseDialog(page, opener, dialog) {
  await opener.scrollIntoViewIfNeeded();
  const before = await shellLayout(page);
  const openerElement = await opener.elementHandle();
  const openerBefore = await openerElement.boundingBox();
  await opener.press('Enter');
  await dialog.waitFor();
  assert.deepEqual(await shellLayout(page), before);
  assert.deepEqual(await openerElement.boundingBox(), openerBefore);
  const dialogBounds = await dialog.boundingBox();
  assert.ok(dialogBounds.width > 0 && dialogBounds.height > 0);
  assert.ok(dialogBounds.x >= 0 && dialogBounds.y >= 0);
  assert.ok(dialogBounds.x + dialogBounds.width <= before.viewport.width);
  assert.ok(dialogBounds.y + dialogBounds.height <= before.viewport.height);
  const focusedWithin = () => dialog.evaluate((element) => element.contains(document.activeElement));
  assert.ok(await focusedWithin(), '打开浮层后焦点未进入对话框');
  await page.keyboard.press('Tab');
  assert.ok(await focusedWithin(), 'Tab 未到达浮层内的键盘可访问内容');
  const keyboardScrollable = await dialog.evaluate((element) => {
    const region = document.activeElement;
    return element.contains(region) && region.scrollHeight > region.clientHeight
      && ['auto', 'scroll'].includes(getComputedStyle(region).overflowY);
  });
  if (keyboardScrollable) {
    await page.keyboard.press('PageDown');
    await page.waitForFunction(() => document.activeElement.scrollTop > 0);
    assert.deepEqual(await shellLayout(page), before);
  }
  await page.keyboard.press('Shift+Tab');
  assert.ok(await focusedWithin(), 'Shift+Tab 让焦点离开浮层');
  const overflow = await dialog.evaluate((element) => Array.from(element.querySelectorAll('*')).some((region) =>
    ['auto', 'scroll'].includes(getComputedStyle(region).overflowY) && region.scrollHeight > region.clientHeight));
  await page.keyboard.press('Escape');
  await dialog.waitFor({ state: 'hidden' });
  assert.ok(await focusIsOn(opener), '按 Esc 关闭浮层后未返回入口');
  await opener.click();
  await dialog.waitFor();
  await page.mouse.click(2, 2);
  await dialog.waitFor({ state: 'hidden' });
  assert.ok(await focusIsOn(opener), '点击浮层外部关闭后未返回入口');
  assert.deepEqual(await shellLayout(page), before);
  await openerElement.dispose();
  return { bounds: dialogBounds, contentOverflowsInternally: overflow, keyboardScrollable };
}

async function capture(page, directory, filename) {
  const dismiss = page.locator('.t2-toast-stack').getByRole('button', { name: '关闭', exact: true });
  while (await dismiss.count()) {
    await dismiss.first().click();
    await dismiss.first().waitFor({ state: 'hidden' });
  }
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: join(directory, filename), animations: 'disabled' });
  return filename;
}

export async function verifyBrowser(origin, prefix, evidenceDirectory) {
  const requireBrowser = createRequire(join(resolve(prefix), 'package.json'));
  const { chromium } = requireBrowser('playwright-core');
  const playwright = requireBrowser('playwright-core/package.json').version;
  const runtime = await import(pathToFileURL(requireBrowser.resolve('@sparticuz/chromium')));
  const browser = await chromium.launch({
    executablePath: await runtime.default.executablePath(),
    args: runtime.default.args,
    headless: true,
  });
  try {
    const context = await browser.newContext({ acceptDownloads: true, viewport: desktop, locale: 'zh-CN',
      reducedMotion: 'reduce', colorScheme: 'light' });
    const unexpectedRequests = [];
    await context.route('**/*', (route) => {
      const url = new URL(route.request().url());
      if (url.origin === origin) return route.continue();
      unexpectedRequests.push(url.origin);
      return route.abort();
    });
    const page = await context.newPage();
    page.setDefaultTimeout(10_000);
    const errors = [];
    const policyErrors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    page.on('console', (message) => {
      if (message.type() === 'error' && /content security policy/iu.test(message.text())) policyErrors.push(message.text());
    });

    const taskListResponse = page.waitForResponse((response) =>
      response.request().method() === 'GET' && new URL(response.url()).pathname === '/api/tasks');
    const pageResponse = await page.goto(origin);
    assert.equal(pageResponse.status(), 200);
    assert.equal((await taskListResponse).status(), 200);
    const themes = await verifyTheme(page);
    const createdTask = await verifyTaskCreation(page);
    await button(page, '载入工程示例').click();
    await page.getByText('已载入工程示例草稿。', { exact: true }).waitFor();
    await verifyUnsubmittedDraft(page);
    await verifyLanguage(page);
    const desktopLayout = await verifyDesktopSidebar(page);
    await button(page, '根据需求起草指标').click();
    await page.getByText(/^已读回建议 · 修订 /u).waitFor();

    const acknowledge = page.getByLabel('我确认采用本修订的需求、倾向与默认值决定。');
    const confirm = button(page, '确认工程预检输入');
    assert.ok(await confirm.isDisabled());
    await acknowledge.check();
    const [rejected] = await Promise.all([postResponse(page, '/confirm'), confirm.click()]);
    assert.equal(rejected.status(), 422);
    const failure = await rejected.json();
    assert.equal(failure.code, 'configuration_incomplete');
    assert.ok(failure.details.some(({ code }) => code === 'unresolved_default'));
    await page.getByRole('alert').getByText('当前配置仍有待确认项。', { exact: true }).waitFor();
    await page.getByRole('combobox', { name: '处理决定', exact: true }).selectOption('accepted');
    await acknowledge.check();
    const [confirmed] = await Promise.all([postResponse(page, '/confirm'), confirm.click()]);
    await page.getByText(/^配置修订 \d+ 已确认。$/u).waitFor();
    assert.equal(confirmed.status(), 200);
    const { revision } = await confirmed.json();

    await tab(page, panels.handoff).click();
    await button(page, '运行工程预检').click();
    await page.getByText('模型校验', { exact: true }).locator('..').getByText('通过', { exact: true }).waitFor();
    await page.getByText('方法能力', { exact: true }).locator('..').getByText('待验证', { exact: true }).waitFor();
    const downloadPromise = page.waitForEvent('download');
    await page.getByRole('link', { name: '下载同版交接包', exact: true }).click();
    const download = await downloadPromise;
    const name = download.suggestedFilename();
    const bytes = await readFile(await download.path());
    const t3 = readHandoff(bytes, { consumer: 'T3' });
    const t4 = readHandoff(bytes, { consumer: 'T4' });
    assert.match(name, /^t2-review-[0-9a-f-]+\.json$/u);
    assert.deepEqual(t3.binding, t4.binding);
    assert.deepEqual(t3.rules, t4.rules);
    assert.equal(t4.engineeringOnly, true);
    assert.equal(t4.capabilityStatus, 'pending');
    assert.equal(t4.generationReady, false);
    assert.equal(t4.binding.config_revision, revision);
    assert.equal(name, `t2-review-${t4.binding.run_id}.json`);
    assert.equal(await page.getByRole('link', { name: '下载生成派发包', exact: true }).count(), 0);

    const screenshots = [];
    if (evidenceDirectory) {
      await mkdir(evidenceDirectory, { recursive: true });
      await tab(page, panels.requirements).click();
      screenshots.push(await capture(page, evidenceDirectory, 't2-desktop.png'));
      await tab(page, panels.handoff).click();
    }
    const openDetails = button(page, '模型与核验规则');
    const detail = page.getByRole('dialog', { name: '模型与核验规则', exact: true });
    const desktopDetail = await exerciseDialog(page, openDetails, detail);

    await page.setViewportSize(mobile);
    const expand = button(page, '展开任务导航');
    await expand.waitFor();
    const mobileLayout = await shellLayout(page);
    const drawer = page.getByRole('dialog', { name: '任务历史', exact: true });
    const mobileDrawer = await exerciseDialog(page, expand, drawer);
    const mobileDetail = await exerciseDialog(page, openDetails, detail);
    assert.ok(mobileDetail.keyboardScrollable, '窄屏的长模型详情未在浮层内部按键滚动');
    await verifyMobileFields(page);
    if (evidenceDirectory) {
      screenshots.push(await capture(page, evidenceDirectory, 't2-mobile.png'));
    }
    const mobileEvidence = await verifyEvidenceImport(page);
    assert.ok(mobileEvidence.keyboardScrollable, '窄屏的完整出处信息未在浮层内部按键滚动');
    await expand.click();
    await drawer.getByRole('button', { name: new RegExp(createdTask.title, 'u') }).click();
    await drawer.waitFor({ state: 'hidden' });
    const request = page.getByRole('textbox', { name: '自然语言读片需求', exact: true });
    assert.equal(await request.inputValue(), createdTask.request);
    assert.deepEqual(errors, []);
    assert.deepEqual(policyErrors, []);
    assert.deepEqual(unexpectedRequests, []);
    return { playwrightCore: playwright, chromium: browser.version(), downloadedBytes: bytes.length,
      downloadedPurpose: t4.purpose, modelValid: t4.modelValid, capability: t4.capabilityStatus,
      consumerBindingsMatch: true, dispatchLink: false, pageErrors: errors.length, policyErrors: policyErrors.length, defaultRequired: true,
      selectedRevision: revision, realTaskDraftFieldsPersisted: true, unsavedDraftPreservedAcrossTabs: true,
      tabsCloseReopenAndReorder: true, localeSwitchAndPersistence: true,
      themes, desktopLayout, mobileLayout,
      desktopDetail, mobileDetail, mobileDrawer, mobileEvidence, mobileReadingFieldsFit: true, mobileTaskReopened: true, screenshots };
  } finally {
    await browser.close();
  }
}
