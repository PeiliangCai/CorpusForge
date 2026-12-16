import assert from 'node:assert/strict';
import { once } from 'node:events';
import test from 'node:test';
import { makeBatchFixture, makeRetainedFixture } from '../fixtures/evidence/synthetic-package.mjs';
import { readHandoff } from '../src/handoff.mjs';
import { createWorkbenchServer } from '../src/server.mjs';

const testModel = {
  proposeRequirements({ text, tendencies, mode }) {
    assert.equal(mode, 'fixture');
    const [lower, upper, targetCount] = text.match(/\d+/g).map(Number);
    return {
      engineeringOnly: true,
      requirements: [{ id: 'range', kind: 'measurement_range', label: '最大轴位长径', metric: 'max_axial_diameter',
        unit: 'mm', tendencyId: tendencies[0].id, lower, upper }],
      configPatch: { targetCount }, defaults: [], diagnostics: [],
    };
  },
  buildModel(snapshot, context) {
    assert.equal(snapshot.mode, 'fixture');
    assert.equal(context.confirmationEvent.type, 'fixture_preflight_confirmed');
    const items = snapshot.confirmedValues.requirements.map(({ id, tendencyId, lower, upper }) => ({ id, tendencyId, lower, upper }));
    return { engineeringOnly: true, model: { ranges: items }, rules: items, modelValid: true, capabilityStatus: 'pending', diagnostics: [] };
  },
};

async function start(t, modeling = testModel) {
  const { server } = createWorkbenchServer({ database: ':memory:', modeling, modelingOptions: { pi: false } });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => new Promise((resolve, reject) => server.close((error) => error ? reject(error) : resolve())));
  const base = `http://127.0.0.1:${server.address().port}`;
  async function call(path, method = 'GET', body, expectedStatus = 200) {
    const json = body && !(body instanceof Uint8Array);
    const response = await fetch(base + path, { method, body: json ? JSON.stringify(body) : body,
      headers: json ? { 'content-type': 'application/json' } : {} });
    const value = await response.json();
    assert.equal(response.status, expectedStatus, JSON.stringify(value));
    return value;
  }
  return { base, call };
}

const edit = (call, path, draft, config) => call(path, 'PUT', { revision: draft.revision, config });
const propose = (call, path, draft) => call(`${path}/proposal`, 'POST', { revision: draft.revision });
const confirm = (call, path, draft, expected = 200) => call(`${path}/confirm`, 'POST', {
  revision: draft.revision, actor: '工程 HTTP 测试', acknowledge: true,
}, expected);

test('the built-in example reaches the actual model and TrueOpt from standard HTTP entry points', async (t) => {
  const { call } = await start(t, null);
  const example = await call('/api/tasks/example', 'POST', undefined, 201);
  const path = `/api/tasks/${example.task.id}`;
  const draft = await propose(call, path, example);
  const saved = await edit(call, path, draft, { defaultDecisions: [{ id: 'augmentation-mode', status: 'accepted' }] });
  const first = await call(`${path}/confirm`, 'POST', { revision: saved.revision, acknowledge: true });
  assert.equal(first.confirmation.actor_source, 'local_operator');
  const original = await call(`${path}/runs`, 'POST', { purpose: 'preflight', requestKey: 'builtin-original', snapshot: first.snapshot });
  assert.equal(original.result.modelValid, true);
  assert.equal(original.result.model.algebraicProjection.validation, 'valid');
  assert.equal(original.result.rules.find(({ kind }) => kind === 'preserve_finding').review.observableChecks.length, 2);

  const requestText = '工程样例。对合成轴位 CT 参考切片做局部增广。在同一病灶保留椭圆形与边界清楚，目标交付 6 组图文对，累计候选上限 13。整批入选图文对中符合该倾向的占比至少 60%。';
  const edited = await edit(call, path, first, { requestText });
  const revised = await propose(call, path, edited);
  assert.equal(revised.config.targetCount, 6);
  assert.equal(revised.config.candidateLimit, 13);
  const second = await confirm(call, path, revised);
  const newRun = await call(`${path}/runs`, 'POST', { purpose: 'preflight', requestKey: 'builtin-revision', snapshot: second.snapshot });
  assert.equal(newRun.result.modelValid, true);
  assert.equal(newRun.result.capabilityStatus, 'pending');
  assert.equal(newRun.result.rules.find(({ kind }) => kind === 'batch_share').targetShare, 0.6);
  assert.notEqual(original.binding.rules_version, newRun.binding.rules_version);
});

test('HTTP serves the workbench and new wording updates model inputs while old versions remain readable', async (t) => {
  const { base, call } = await start(t);
  const page = await fetch(base);
  assert.equal(page.status, 200);
  const html = await page.text();
  assert.match(html, /载入工程示例/u);
  const script = html.match(/<script\b[^>]*\bsrc="(\/_next\/[^" ]+\.js)"/u)?.[1];
  const stylesheet = html.match(/<link\b[^>]*\bhref="(\/_next\/[^" ]+\.css)"/u)?.[1];
  assert.ok(script, '首页必须引用构建后的 Next.js 脚本');
  assert.ok(stylesheet, '首页必须引用构建后的工作台样式');
  const [scriptResponse, styleResponse] = await Promise.all([fetch(base + script), fetch(base + stylesheet)]);
  assert.equal(scriptResponse.status, 200);
  assert.equal(styleResponse.status, 200);
  assert.match(scriptResponse.headers.get('content-type'), /javascript/u);
  assert.match(styleResponse.headers.get('content-type'), /css/u);
  assert.equal((await fetch(`${base}/api/tasks`, { headers: { origin: 'https://other.invalid' } })).status, 403);

  const example = await call('/api/tasks/example', 'POST', undefined, 201);
  const path = `/api/tasks/${example.task.id}`;
  assert.equal(example.task.mode, 'fixture');
  const original = await edit(call, path, example, { requestText: '工程任务：长径 10 至 20 毫米，目标交付 5。' });
  const proposal = await propose(call, path, original);
  assert.equal(proposal.config.requirements.length, 1);
  assert.equal(proposal.config.requirements[0].lower, 10);
  assert.equal(proposal.config.targetCount, 5);
  assert.equal((await confirm(call, path, proposal, 422)).code, 'configuration_incomplete');
  const saved = await edit(call, path, proposal, { defaultDecisions: [{ id: 'augmentation-mode', status: 'accepted' }] });
  const old = await confirm(call, path, saved);
  const firstRun = await call(`${path}/runs`, 'POST', { purpose: 'preflight', requestKey: 'http-1', snapshot: old.snapshot });
  assert.equal(firstRun.result.rules[0].lower, 10);

  const wording = await edit(call, path, old, { requestText: '工程任务：长径 12 至 18 毫米，目标交付 6。' });
  const newer = await propose(call, path, wording);
  assert.equal(newer.config.requirements.length, 1);
  assert.equal(newer.config.requirements[0].lower, 12);
  assert.equal(newer.config.requirements[0].upper, 18);
  assert.equal(newer.config.targetCount, 6);
  assert.equal(newer.snapshot, null);
  const current = await confirm(call, path, newer);
  const secondRun = await call(`${path}/runs`, 'POST', { purpose: 'preflight', requestKey: 'http-2', snapshot: current.snapshot });
  assert.equal(secondRun.result.rules[0].lower, 12);
  assert.notEqual(secondRun.binding.rules_version, firstRun.binding.rules_version);
  const oldBundle = await call(`${path}/handoffs/${firstRun.id}?purpose=preflight`);
  const bundle = await call(`${path}/handoffs/${secondRun.id}?purpose=preflight`);
  assert.equal(oldBundle.artifacts.rules[0].lower, 10);
  assert.equal(bundle.artifacts.rules[0].lower, 12);
  const rawBundle = JSON.stringify(bundle);
  assert.deepEqual(readHandoff(rawBundle, { consumer: 'T3', purpose: 'preflight' }).binding,
    readHandoff(rawBundle, { consumer: 'T4', purpose: 'preflight' }).binding);
  assert.equal((await call(`${path}/handoffs/${secondRun.id}?purpose=dispatch`, 'GET', undefined, 422)).code, 'generation_not_ready');
  const retained = await call(`${path}?revision=${old.revision}`);
  assert.equal(retained.readOnly, true);
  assert.equal(retained.confirmation.id, old.confirmation.id);
  assert.equal((await call(`${path}/runs`, 'POST', { purpose: 'preflight', requestKey: 'expired', snapshot: old.snapshot }, 409)).code, 'stale_revision');

  const handEdited = await edit(call, path, current, { targetCount: 8, requirements: [{ ...current.config.requirements[0], lower: 14 }],
    requestText: '工程任务：长径 13 至 17 毫米，目标交付 7。' });
  const conflict = await propose(call, path, handEdited);
  assert.equal(conflict.config.targetCount, 8);
  assert.equal(conflict.config.requirements[0].lower, 14);
  assert.deepEqual(conflict.proposalConflicts.map(({ id }) => id), ['requirement:range', 'field:targetCount']);
  assert.equal((await confirm(call, path, conflict, 422)).code, 'configuration_incomplete');
  const accepted = await call(`${path}/proposal/resolve`, 'POST', { revision: conflict.revision, conflictId: 'requirement:range', resolution: 'adopt' });
  const retainedManual = await call(`${path}/proposal/resolve`, 'POST', { revision: accepted.revision, conflictId: 'field:targetCount', resolution: 'keep' });
  assert.equal(retainedManual.config.requirements[0].lower, 13);
  assert.equal(retainedManual.config.targetCount, 8);
  assert.equal(retainedManual.proposalConflicts.length, 0);
  assert.ok((await confirm(call, path, retainedManual)).snapshot);
});

test('HTTP imports both T1 package shapes, preserves the complete original and denies engineering inputs on real tasks', async (t) => {
  const { call } = await start(t);
  const example = await call('/api/tasks/example', 'POST', undefined, 201);
  const path = `/api/tasks/${example.task.id}`;
  const doctor = await call(`${path}/sources`, 'POST', { revision: example.revision, sourceType: 'doctor',
    text: '合成医生描述：同一病灶紧邻胸膜。', sourceRef: '工程测试引用 DOC-01', modality: 'CT' });
  assert.ok(doctor.tendencies.some((item) => item.sourceType === 'doctor' && item.provenance.engineeringOnly));
  const fixture = makeRetainedFixture();
  const imported = await call(`${path}/imports?revision=${doctor.revision}&name=single.tar.gz`, 'POST', fixture.archive());
  const literature = imported.tendencies.find((item) => item.sourceType === 'literature');
  assert.equal(literature.originalText, '本例右肺上叶结节边缘呈分叶状。');
  assert.equal(literature.figures.paired[0].assets[0].packagePath, 'figures/synthetic.png');
  assert.equal(literature.approval.medicalQualityApproved, false);
  assert.equal(imported.background.length, 1);
  assert.equal(imported.config.tendencyDecisions.find(({ tendencyId }) => tendencyId === literature.id).selected, false);

  const second = makeRetainedFixture({ runId: 'batch-example', textVersion: 'synthetic-v2' });
  const batch = makeBatchFixture([{ run_id: 'batch-example', document_id: 'synthetic-paper', original_filename: 'batch.pdf',
    package: 'batch-example.tar.gz', kept_count: 2 }], { 'batch-example.tar.gz': second.archive() });
  const total = await call(`${path}/imports?revision=${imported.revision}&name=batch.tar.gz`, 'POST', batch);
  assert.equal(total.imports[1].batchId, 'synthetic-batch');
  assert.equal(total.background.length, 2);
  const choices = total.config.tendencyDecisions.map((item) => item.tendencyId === literature.id ? { ...item, selected: true, applyRewrite: true } : item);
  const edited = await edit(call, path, total, { tendencyDecisions: choices, defaultDecisions: [{ id: 'augmentation-mode', status: 'accepted' }] });
  const approved = await confirm(call, path, edited);
  assert.equal(approved.snapshot.tendencies.find(({ id }) => id === literature.id).originalText, literature.originalText);
  assert.equal(approved.snapshot.confirmed_values.tendencyDecisions.find(({ tendencyId }) => tendencyId === literature.id).text, '结节边缘呈分叶状。');
  assert.equal(approved.snapshot.unselected_tendencies.length, 1);

  const real = await call('/api/tasks', 'POST', { mode: 'real', taskType: '读片图文对数据增广' }, 201);
  const realPath = `/api/tasks/${real.task.id}`;
  const rejected = await call(`${realPath}/imports?revision=1`, 'POST', fixture.archive(), 422);
  assert.equal(rejected.code, 'engineering_source');
  const manual = await call(`${realPath}/sources`, 'POST', { revision: 1, sourceType: 'doctor', text: '工程医生示例',
    sourceRef: '工程测试引用 DOC-01', fixture: true }, 422);
  assert.equal(manual.code, 'engineering_source');
  assert.equal((await confirm(call, realPath, real, 422)).code, 'configuration_incomplete');
  const saved = await call(realPath);
  assert.equal(saved.confirmation, null);
  assert.deepEqual(saved.tendencies, []);
});
