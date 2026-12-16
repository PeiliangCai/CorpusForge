import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

const exec = promisify(execFile);
const project = fileURLToPath(new URL('../', import.meta.url));
const playwrightPrefix = process.env.CORPUSFORGE_PLAYWRIGHT_PREFIX;
const require = createRequire(playwrightPrefix ? join(resolve(playwrightPrefix), 'package.json') : import.meta.url);
const { chromium } = require('playwright-core');
const origin = new URL(process.argv[2] || 'http://127.0.0.1:4325').origin;
assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/u, '浏览器验收需要一个独立的本机服务');
assert.notEqual(new URL(origin).port, '4315', '请为写入型验收使用隔离数据目录和端口');
const evidence = process.argv[3] ? resolve(process.argv[3]) : null;
const reference = process.argv[4] || '';
const target = '结肠 CT 图文对研究';
const other = '普通任务 · 独立配置';
const checks = {};

const desktop = { width: 1440, height: 1000 };
const mobile = { width: 390, height: 844 };
const button = (page, name) => page.getByRole('button', { name, exact: true });
const heading = (page, name) => page.getByRole('heading', { name, exact: true });
const activeStage = (page, key, phone = false) => page.locator(`#${phone ? 'mobile-workflow' : 'workflow'} [data-value="${key}"]`);
const wait = (page, key, value) => page.waitForURL((url) => url.searchParams.get(key) === value);
const sha256 = (bytes) => createHash('sha256').update(bytes).digest('hex');

async function expectEnabled(locator, enabled) {
  await locator.waitFor();
  assert.equal(await locator.isEnabled(), enabled);
}

async function expectFitted(page, width) {
  const layout = await page.evaluate(() => ({
    viewport: window.innerWidth,
    document: document.documentElement.scrollWidth,
    content: document.querySelector('.main').scrollWidth,
    main: document.querySelector('.main').clientWidth,
  }));
  assert.equal(layout.viewport, width);
  assert.equal(layout.document, width, '页面出现水平溢出');
  assert.equal(layout.content, layout.main, '主内容出现水平溢出');
  return layout;
}

async function capture(page, filename) {
  if (!evidence) return;
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: join(evidence, filename), animations: 'disabled' });
}

async function createTask(page, title) {
  await button(page, '新建任务').click();
  const dialog = page.getByRole('dialog', { name: '新建研究任务' });
  await dialog.getByLabel('任务名称').fill(title);
  await dialog.getByRole('button', { name: '创建任务', exact: true }).click();
  await heading(page, title).waitFor();
  return new URL(page.url()).searchParams.get('task');
}

async function taskRecord(page, taskId) {
  const response = await page.request.get(`${origin}/api/tasks/${taskId}`);
  assert.ok(response.ok());
  return response.json();
}

async function download(page, linkName, filename, output) {
  const [event] = await Promise.all([
    page.waitForEvent('download'),
    page.getByRole('link', { name: linkName, exact: true }).click(),
  ]);
  assert.equal(await event.failure(), null);
  const path = join(output, filename);
  await event.saveAs(path);
  return path;
}

async function assertImages(locator) {
  await locator.first().waitFor();
  for (const image of await locator.all()) {
    await image.scrollIntoViewIfNeeded();
    await image.evaluate(async (element) => {
      if (!element.complete) {
        await new Promise((accept, reject) => {
          element.addEventListener('load', accept, { once: true });
          element.addEventListener('error', () => reject(new Error(element.currentSrc || element.src)), { once: true });
        });
      }
      await element.decode();
      if (element.naturalWidth < 100 || element.naturalHeight < 100) throw new Error('浏览器未读回预期样本图像');
    });
  }
}

function testPdf(text) {
  const content = `BT /F1 12 Tf 32 76 Td (${text}) Tj ET`;
  const records = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Count 1 /Kids [3 0 R] >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 250 100] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
    `<< /Length ${content.length} >>\nstream\n${content}\nendstream`,
  ];
  let pdf = '%PDF-1.4\n';
  const xref = records.map((record, index) => {
    const offset = pdf.length;
    pdf += `${index + 1} 0 obj\n${record}\nendobj\n`;
    return `${String(offset).padStart(10, '0')} 00000 n \n`;
  }).join('');
  const tableOffset = pdf.length;
  pdf += `xref\n0 6\n0000000000 65535 f \n${xref}trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n${tableOffset}\n%%EOF\n`;
  return Buffer.from(pdf, 'ascii');
}

function watch(context, expectedOrigin) {
  const failures = [];
  const writes = [];
  context.on('page', (page) => page.on('pageerror', (error) => failures.push(error.message)));
  context.on('request', (request) => {
    if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(request.method())) {
      writes.push([request.method(), new URL(request.url()).pathname]);
    }
  });
  context.on('response', (response) => {
    const endpoint = new URL(response.url()).pathname;
    if (response.status() === 404 && endpoint.endsWith('/job')) return;
    if (response.status() >= 400) failures.push(`HTTP ${response.status()} ${endpoint}`);
  });
  return context.route('**/*', (route) => {
    const { origin: requestOrigin } = new URL(route.request().url());
    if (requestOrigin === expectedOrigin) return route.continue();
    failures.push(`非本机同源请求 ${requestOrigin}`);
    return route.abort();
  }).then(() => ({ writes, failures }));
}

const output = await mkdtemp(join(tmpdir(), 'corpusforge-workbench-browser-'));
if (evidence) await mkdir(evidence, { recursive: true });
const browser = await chromium.launch({
  headless: true,
  executablePath: process.env.CORPUSFORGE_CHROMIUM_PATH || undefined,
  args: process.env.CORPUSFORGE_CHROMIUM_PATH ? (require('@sparticuz/chromium').default?.args ?? ['--no-sandbox']) : [],
});
try {
  const context = await browser.newContext({ viewport: desktop, acceptDownloads: true, locale: 'zh-CN', reducedMotion: 'reduce' });
  const observed = await watch(context, origin);
  const page = await context.newPage();
  page.setDefaultTimeout(12_000);
  await page.goto(origin);
  await heading(page, '论文资料库').waitFor();
  checks.desktop = await expectFitted(page, desktop.width);
  const taskId = await createTask(page, target);
  assert.ok(taskId);
  const picker = page.getByLabel('资料库论文');
  const another = await picker.locator('option').evaluateAll((options) => options.find((item) => item.value && item.value !== 'MED03')?.value);
  assert.ok(another);
  await picker.selectOption(another);
  await wait(page, 'paper', another);
  await picker.selectOption('MED03');
  await wait(page, 'paper', 'MED03');
  await page.getByText('印刷页 23', { exact: true }).waitFor();
  await button(page, '选用此研究病例').click();
  await button(page, '绑定论文原句').click();
  await button(page, '原句已绑定').waitFor();
  const bound = await taskRecord(page, taskId);
  assert.equal(bound.background[0].sourceRef.documentId, 'MED03');
  assert.equal(bound.background[0].sourceRef.physicalPage, 3);
  assert.match(bound.background[0].originalText, /lesion site, type,\nsize,/u);
  await button(page, '去配置需求').click();
  await button(page, '载入公开案例草稿').click();
  await page.getByLabel('目标交付数量').waitFor();
  await page.waitForFunction(() => document.querySelector('[data-config=targetCount]').value === '2');
  assert.equal(await page.getByLabel('累计候选上限', { exact: true }).inputValue(), '6');
  await expectEnabled(button(page, '确认此版本'), false);
  const draft = await taskRecord(page, taskId);
  assert.equal(draft.confirmation, null);
  assert.equal(draft.runs.length, 0);
  assert.equal(draft.config.defaults.find(({ id }) => id === 'augmentation-mode').status, 'pending');
  await page.getByLabel('增广方式 · 处理方式').selectOption('accepted');
  await expectEnabled(button(page, '确认此版本'), false);
  await button(page, '保存草稿').click();
  const acknowledgement = page.getByLabel('我已核对本版读片要求、来源及默认值决定。');
  await acknowledgement.waitFor();
  await acknowledgement.check();
  await page.getByLabel('确认人（可选）').fill('本机浏览器验收');
  await button(page, '确认此版本').click();
  await button(page, '开始建模').click();
  await button(page, '去运行增广').click();
  await expectEnabled(button(page, '启动 T3–T5'), true);
  const runId = new URL(page.url()).searchParams.get('run');
  assert.ok(runId);
  await page.getByText('生成设置', { exact: true }).click();
  const settings = await page.getByLabel('控制点数').evaluate((input) => [input.min, input.step]);
  assert.deepEqual(settings, ['3', '1']);
  for (const label of ['允许边缘（px）', '最大位移（px）']) {
    const limits = await page.getByLabel(label).evaluate((input) => [input.min, input.step]);
    assert.deepEqual(limits, ['1', '1']);
  }
  await button(page, '启动 T3–T5').click();
  await activeStage(page, 't5').click();
  await page.getByRole('link', { name: '下载交付 ZIP', exact: true }).waitFor({ timeout: 120_000 });

  const zipPath = await download(page, '下载交付 ZIP', 'delivery.zip', output);
  const reportPath = await download(page, '下载验收报告 JSON', 'run-report.json', output);
  const report = JSON.parse(await readFile(reportPath, 'utf8'));
  assert.equal(report.status, 'delivered');
  assert.equal(report.qualified_pairs, 2);
  assert.equal(report.counts.generated_candidate_count, 3);
  assert.equal(report.rounds, 3);
  const zipBytes = await readFile(zipPath);
  assert.equal(sha256(zipBytes), report.delivery_sha256);
  await exec(process.env.CORPUSFORGE_PYTHON || 'python3',
    [join(project, 'check_delivery.py'), '--bundle', zipPath]);
  const cards = page.locator('.sample-card');
  assert.equal(await cards.count(), 2);
  for (const card of await cards.all()) assert.match(await card.locator('.caption').innerText(), /[\d.]+\s*mm|[\d.]+\s*毫米/u);
  await assertImages(cards.locator('img'));
  await page.evaluate(() => window.scrollTo(0, 0));
  await capture(page, 'desktop-delivery.png');
  await button(page, '查看逐轮筛选').click();
  await heading(page, '筛选记录').waitFor();
  for (let number = 1; number <= 3; number++) await page.locator('.round-list').getByText(`第 ${number} 轮`, { exact: true }).waitFor();
  await page.getByLabel('按轮次筛选').selectOption({ label: '第 2 轮' });
  assert.equal(await button(page, '查看候选').count(), 1);
  await button(page, '查看候选').click();
  await heading(page, '核验记录').waitFor();
  await page.keyboard.press('Escape');
  await page.goBack();
  await heading(page, '本次任务交付').waitFor();
  await page.reload();
  await heading(page, '本次任务交付').waitFor();
  assert.equal(new URL(page.url()).searchParams.get('task'), taskId);
  assert.equal(new URL(page.url()).searchParams.get('run'), runId);
  await button(page, '查看图文与核验').first().click();
  const detail = page.getByRole('dialog', { name: '候选图文与核验' });
  await detail.getByText('读片配文', { exact: true }).waitFor();
  await detail.getByText('配文依据', { exact: false }).waitFor();
  await assertImages(detail.locator('img'));
  await page.keyboard.press('Escape');
  checks.publicDelivery = {
    taskId, runId, confirmedRevision: report.binding.config_revision, generated: 3, qualified: 2, rounds: 3,
    zipBytes: zipBytes.length, zipSha256: report.delivery_sha256, browserReadbackAfterBackAndReload: true,
  };

  const ordinaryId = await createTask(page, other);
  const uploadName = '浏览器本机验证.pdf';
  const uploadSource = testPdf(`Workbench upload smoke test ${ordinaryId}`);
  await page.getByLabel('上传论文', { exact: true }).setInputFiles({ name: uploadName, mimeType: 'application/pdf', buffer: uploadSource });
  await page.getByText('论文已上传。可在下方选择运行论文抽取。', { exact: true }).waitFor();
  assert.match(new URL(page.url()).searchParams.get('paper'), /^paper-/u);
  await page.getByText('按 PDF 页码选择原文', { exact: true }).click();
  await expectEnabled(button(page, '读取本页'), false);
  await page.getByText('运行抽取或打开已有抽取结果', { exact: true }).click();
  const intake = await (await page.request.get(`${origin}/api/workflow/intake`)).json();
  if (!intake.t1.capabilities.extraction_start) {
    await page.getByText('T1 当前没有可启动的抽取模型。可以使用已登记原文或已有保留包。', { exact: true }).waitFor();
  }
  await page.getByLabel('资料库论文').selectOption('MED03');
  await wait(page, 'paper', 'MED03');
  await page.getByText('印刷页 23', { exact: true }).waitFor();
  await page.getByText('按 PDF 页码选择原文', { exact: true }).click();
  await page.getByLabel('PDF 页码').fill('3');
  await button(page, '读取本页').click();
  const lines = page.locator('.source-lines input[type=checkbox]');
  await lines.first().check();
  await button(page, '绑定所选原文').click();
  await page.getByText('所选论文原文已绑定到本任务。', { exact: true }).waitFor();
  await button(page, '去配置需求').click();
  assert.equal(await button(page, '载入公开案例草稿').count(), 0, '任意 MED03 段落不能替代已登记的公开示例原句');
  await page.getByText('添加医生或操作者原句', { exact: true }).click();
  const sourceText = '同一病灶最大轴位长径为 79.30 至 79.32 毫米。';
  await page.getByLabel('出处与定位').fill('普通流程测试读片记录');
  await page.getByLabel('来源原句').fill(sourceText);
  await button(page, '保存来源原句').click();
  await page.getByLabel('本版采用这条倾向').check();
  await page.getByLabel('自然语言读片需求').fill(`${sourceText}目标交付 1 对。累计候选上限 3。`);
  await page.getByLabel('读片输入', { exact: true }).fill('单张结肠 CT 及同层标注');
  await page.getByLabel('读片输出与配文规范').fill('measurement');
  await page.getByLabel('下游目标模型').fill('独立评估模型待定');
  await page.getByLabel('目标交付数量').fill('1');
  await page.getByLabel('累计候选上限', { exact: true }).fill('3');
  await button(page, '按需求起草指标').click();
  await page.getByLabel('下限', { exact: true }).waitFor();
  await page.getByText('绑定素材、病灶与倾向', { exact: true }).click();
  await page.getByLabel('素材清单').selectOption('colon_219');
  await button(page, '保存素材绑定').click();
  await page.getByText('素材、病灶与倾向已绑定到当前草稿。', { exact: true }).waitFor();
  await expectEnabled(button(page, '确认此版本'), false);
  await activeStage(page, 't3').click();
  await expectEnabled(button(page, '启动 T3–T5'), false);
  const ordinary = await taskRecord(page, ordinaryId);
  assert.equal(ordinary.config.references[0].materialRegistryId, 'colon_219');
  assert.equal(ordinary.confirmation, null);
  assert.equal(ordinary.runs.length, 0);
  assert.equal(ordinary.background.length, 1);
  assert.equal(ordinary.tendencies.length, 1);
  assert.equal(ordinary.config.targetCount, 1);
  assert.equal(observed.writes.filter(([method, path]) => method === 'POST' && path.endsWith('/job')).length, 1);
  await activeStage(page, 't1').click();
  await page.getByLabel('资料库论文').selectOption('L07');
  await wait(page, 'paper', 'L07');
  await page.getByText('L07', { exact: true }).waitFor();
  await page.getByText('运行抽取或打开已有抽取结果', { exact: true }).click();
  const extraction = page.getByLabel('已有抽取运行');
  await extraction.waitFor();
  const priorRun = await extraction.locator('option').evaluateAll((items) => items.find((item) => item.value)?.value);
  await extraction.selectOption(priorRun);
  await button(page, '导入本次保留包').click();
  await page.getByText('该次抽取的保留包已导入。', { exact: true }).waitFor();
  const retained = await taskRecord(page, ordinaryId);
  assert.ok(retained.tendencies.length > ordinary.tendencies.length);
  assert.equal(retained.config.references[0].materialRegistryId, 'colon_219');
  checks.ordinaryDraft = {
    uploadedPdf: true, configuredT1ExtractionAvailable: intake.t1.capabilities.extraction_start,
    manualExcerpt: true, manualSource: true, boundRegisteredMaterial: true, unconfirmedGenerationDisabled: true,
    retainedPackageImported: true,
  };

  await button(page, '任务记录').click();
  await page.getByRole('dialog', { name: '任务记录' }).locator('[data-action=select-task]').filter({ hasText: target })
    .and(page.locator(`[data-value="${taskId}"]`)).click();
  await heading(page, '本次任务交付').waitFor();
  assert.equal(new URL(page.url()).searchParams.get('run'), runId);
  checks.publicDelivery.reopenedThroughTaskHistory = true;
  await page.setViewportSize(mobile);
  checks.mobile = await expectFitted(page, mobile.width);
  await activeStage(page, 't4', true).click();
  await heading(page, '筛选记录').waitFor();
  await activeStage(page, 't5', true).click();
  await assertImages(page.locator('.sample-card img'));
  await page.evaluate(() => window.scrollTo(0, 0));
  await capture(page, 'mobile-delivery.png');
  assert.deepEqual(observed.failures, []);
  checks.sameOriginOnly = true;

  if (reference) {
    const url = new URL(reference);
    assert.match(url.origin, /^http:\/\/127\.0\.0\.1:4315$/u);
    const real = await browser.newContext({ viewport: desktop, locale: 'zh-CN' });
    const proof = await watch(real, url.origin);
    const pageReference = await real.newPage();
    await pageReference.goto(url.href);
    await pageReference.getByRole('link', { name: '下载交付 ZIP', exact: true }).waitFor();
    assert.equal(await pageReference.locator('.sample-card').count(), 2);
    await assertImages(pageReference.locator('.sample-card img'));
    assert.deepEqual(proof.writes, []);
    assert.deepEqual(proof.failures, []);
    checks.retainedWorkbench = { verified: true, readOnlyVisit: true, qualified: 2 };
  }

  const result = {
    chromium: browser.version(), playwright: require('playwright-core/package.json').version, checks,
    publicSteps: [
      '新建任务 → 创建任务',
      '选择资料库中的 MED03 → 选用此研究病例 → 绑定论文原句 → 去配置需求',
      '载入公开案例草稿 → 接受增广方式建议值 → 保存草稿 → 勾选确认项 → 确认此版本',
      '开始建模 → 去运行增广 → 启动 T3–T5',
      '验收与交付 → 查看图文与核验 → 下载交付 ZIP、下载验收报告 JSON',
    ],
    screenshots: evidence ? ['desktop-delivery.png', 'mobile-delivery.png'] : [],
  };
  if (evidence) await writeFile(join(evidence, 'browser-report.json'), JSON.stringify(result, null, 2) + '\n');
  console.log(JSON.stringify(result, null, 2));
} finally {
  await browser.close();
  await rm(output, { recursive: true, force: true });
}
