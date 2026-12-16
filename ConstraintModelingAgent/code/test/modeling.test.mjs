import assert from 'node:assert/strict';
import { once } from 'node:events';
import { mkdtemp, readdir, rm } from 'node:fs/promises';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { loadT2Case } from '../trueopt/adapter.mjs';
import { makeManualTendency } from '../src/evidence-tendency.mjs';
import { makeSnapshot, readHandoff, snapshotDigest } from '../src/handoff.mjs';
import { buildModel, proposeRequirements } from '../src/modeling.mjs';
import { WorkbenchStore } from '../src/store.mjs';
import { Workbench } from '../src/workbench.mjs';
import { initialValues } from '../src/workbench-config.mjs';

const task = { id: 'modeling-engineering-a02', task_type: '图文对读片增广', config_id: 'modeling-config', mode: 'fixture' };
const literature = {
  id: 'lit-size', sourceType: 'literature', sourceRef: { documentId: 'fixture-paper', locator: '合成文献第 4 页', recordVersion: 3 },
  originalText: '本例病灶最大轴位长径为 39 mm。', tags: ['大小'],
  context: { status: 'provided', modality: { value: 'CT' }, diseaseOrLesion: { value: '工程结节' } },
  approval: { text: 'unconfirmed', image: 'unconfirmed', medicalQualityApproved: false }, provenance: { fixture: true },
};
const doctor = {
  id: 'doc-joint', sourceType: 'doctor', sourceRef: { locator: '工程医生录入 D-1', revision: 2 },
  originalText: '同一病灶呈椭圆形或分叶状，边界清楚，未见毛刺，但可能分叶。', tags: ['形态', '边界'],
  context: { status: 'provided', modality: { value: 'CT' } }, provenance: { fixture: true },
};
const user = {
  id: 'user-round', sourceType: 'user', sourceRef: { locator: '工程用户录入 U-1' },
  originalText: '病灶呈圆形。', tags: ['形态'], provenance: { fixture: true },
};
const evidence = [literature, doctor, user];

function referenceFor({ id }, patch = {}) {
  return {
    id: `source-${id}`, imageRef: `fixture://source/${id}`, annotationRef: `fixture://annotation/${id}`, lesionRef: `lesion-${id}`,
    modality: 'CT', cancerType: '工程结节', scope: '单张轴位切片', pixelSpacingMm: [0.63, 0.79], applicableTendencyIds: [id], ...patch,
  };
}

function confirmed(tendencies, { revision = 1, values: changes = {}, taskPatch = {} } = {}) {
  const metadata = { ...task, ...taskPatch };
  const values = initialValues('对合成轴位 CT 参考切片做局部增广。');
  Object.assign(values, {
    targetCount: 7, candidateLimit: 19, readingInput: '合成轴位 CT 单切片', readingOutput: '工程图文对', trainingModel: '工程模型 B',
    augmentationMode: 'preserve_finding', tendencyDecisions: tendencies.map((source) => ({
      tendencyId: source.id, selected: true, applyRewrite: false, text: source.originalText,
    })),
    references: tendencies.map((source) => referenceFor(source)),
  }, changes);
  if (!changes.defaults) Object.assign(values.defaults[0], { status: 'accepted', confirmedValue: 'preserve_finding' });
  const row = { revision, content: { values, tendencies, background: [], imports: [], feedbackReports: [] } };
  const draft = makeSnapshot(metadata, row);
  const event = {
    id: `confirmed-${revision}`, task_id: metadata.id, config_id: metadata.config_id, config_revision: revision,
    type: metadata.mode === 'fixture' ? 'fixture_preflight_confirmed' : 'confirmed', mode: metadata.mode,
    config_digest: draft.config_digest, actor: 'engineering-fixture actor', confirmed_at: '2026-11-24T09:00:00Z',
  };
  return { snapshot: makeSnapshot(metadata, row, event), event };
}

const diameter = (lower, upper, extra = {}) => ({
  id: 'diameter-range', kind: 'measurement_range', label: '候选病灶长径', tendencyId: literature.id,
  metric: 'max_axial_diameter', lower, upper, unit: 'mm', ...extra,
});

async function archiveDirectory(t) {
  const root = await mkdtemp(join(tmpdir(), 't2-modeling-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  return root;
}

test('the workbench preflight exports the same whole-lesion rule version to T3 and T4', async (t) => {
  const root = await archiveDirectory(t);
  const store = new WorkbenchStore(':memory:');
  t.after(() => store.close());
  const workbench = new Workbench({ store, modelingOptions: { artifactDirectory: root, pi: false } });
  let { task: example, revision } = await workbench.createExample();
  ({ revision } = await workbench.propose(example.id, { revision }));
  ({ revision } = workbench.save(example.id, { revision, config: { defaultDecisions: [{ id: 'augmentation-mode', status: 'accepted' }] } }));
  const { snapshot } = workbench.confirm(example.id, { revision, actor: 'engineering fixture', acknowledge: true });
  const run = await workbench.startRun(example.id, { snapshot, purpose: 'preflight', requestKey: 'joint-engineering-example' });
  assert.equal(run.status, 'completed');
  assert.equal(run.result.modelValid, true);
  assert.equal(run.result.capabilityStatus, 'pending');
  assert.equal(run.generation_ready, false);
  assert.equal(run.result.execution.mode, 'offline_deterministic');
  const saved = await loadT2Case(root, run.result.artifact.version);
  assert.equal(saved.context.confirmationEvent.id, snapshot.confirmation_event_refs[0]);
  assert.deepEqual(saved.context.verificationRules.rules, run.result.rules);
  const bundle = workbench.handoff(example.id, run.id, 'preflight');
  const t3 = readHandoff(JSON.stringify(bundle), { consumer: 'T3', purpose: 'preflight' });
  const t4 = readHandoff(JSON.stringify(bundle), { consumer: 'T4', purpose: 'preflight', expectedBinding: t3.binding });
  assert.equal(saved.context.verificationRules.revision, t4.binding.rules_version);
  assert.deepEqual(t3.rules, t4.rules);
  const joint = t4.rules.find(({ kind }) => kind === 'preserve_finding');
  assert.deepEqual(joint.review.observableChecks.map(({ concept }) => concept), ['oval_shape', 'clear_margin']);
  assert.equal(joint.applicability.sameLesion, true);
  assert.equal(joint.review.wholeStatement, true);
  assert.equal(joint.tendencyVersion, run.result.tendencies[0].tendencyVersion);
  assert.equal(t4.engineeringOnly, true);
  assert.equal(t4.generationReady, false);
});

test('independent new request and two revisions compile changed confirmed ranges, shares and counts and archive both', async (t) => {
  const root = await archiveDirectory(t);
  const request = (low, high, share, target, cap) => `对合成轴位 CT 参考切片做局部增广。lit-size 候选最大轴位长径为 ${low} 至 ${high} 毫米。doc-joint 整批入选占比${share}。目标交付 ${target} 组图文对。累计候选上限 ${cap}。`;
  const configs = [];
  for (const [revision, text] of [
    [1, request(18, 26, '至少 40%', 7, 19)], [2, request(16, 23, '65% ± 5%', 9, 28)],
  ]) {
    const draft = await proposeRequirements({ text, tendencies: evidence, config: { ...configs.at(-1)?.snapshot.confirmed_values,
      readingInput: '合成参考切片', readingOutput: '工程图文对', trainingModel: '工程模型 B', references: evidence.map((source) => referenceFor(source)),
    } }, { pi: false, mode: 'fixture' });
    assert.deepEqual(draft.diagnostics, []);
    const { snapshot, event } = confirmed(evidence, { revision, values: { requestText: text, requirements: draft.requirements, ...draft.configPatch } });
    const result = await buildModel(snapshot, { pi: false, artifactDirectory: root, confirmationEvent: event });
    assert.equal(result.modelValid, true, JSON.stringify(result.diagnostics));
    assert.equal(result.capabilityStatus, 'pending');
    configs.push({ snapshot, result, draft });
  }
  const [{ result: v1, draft: first }, { result: v2, draft: revised }] = configs;
  assert.deepEqual(first.requirements.map(({ id }) => id), revised.requirements.map(({ id }) => id));
  assert.notEqual(v1.artifact.version, v2.artifact.version);
  assert.notEqual(v1.artifact.modelHash, v2.artifact.modelHash);
  assert.deepEqual(await readdir(root).then((items) => items.sort()), [v1.artifact.version, v2.artifact.version].sort());
  for (const [index, { snapshot, result }] of configs.entries()) {
    const archive = await loadT2Case(root, result.artifact.version);
    assert.equal(archive.context.requirementSnapshot.config_revision, index + 1);
    assert.equal(archive.context.requirementSnapshot.config_digest, snapshot.config_digest);
    assert.deepEqual(archive.context.evidence, evidence);
    assert.deepEqual(archive.context.verificationRules.rules, result.rules);
    assert.deepEqual(Object.keys(result.artifact).sort(), ['artifactId', 'modelHash', 'schemaVersion', 'version']);
    const measure = result.rules.find(({ kind }) => kind === 'measurement_range');
    const share = result.rules.find(({ kind }) => kind === 'batch_share');
    const joint = result.rules.find(({ kind, tendencyId }) => kind === 'preserve_finding' && tendencyId === doctor.id);
    assert.match(measure.originalText, /39 mm/u);
    assert.equal(measure.observation.sourceMustMeetTargetRange, false);
    assert.equal(measure.observation.type, 'external_candidate_measurement');
    assert.equal(measure.observation.unit, 'mm');
    assert.equal(joint.review.sourceLanguage.alternativePresent, true);
    assert.equal(joint.review.sourceLanguage.negationPresent, true);
    assert.equal(joint.review.sourceLanguage.uncertaintyPresent, true);
    assert.equal(result.model.algebraicModel.variables[0].id, 'localDeformation');
    assert.ok(result.model.algebraicModel.parameters.some(({ id, unit }) => id === measure.observation.symbolId && unit === 'mm'));
    assert.match(result.model.algebraicProjection.latex, /S \+ s > 0/u);
    assert.equal(share.denominator, 'all_unique_selected_pairs');
    assert.equal(share.emptySet, 'undefined');
    assert.equal(result.rules[0].candidateLimit, index === 0 ? 19 : 28);
    assert.equal(result.rules[0].targetCount, index === 0 ? 7 : 9);
    assert.deepEqual(result.rules[0].unchangedImage, { candidates: 1, newSamples: 0 });
  }
  assert.equal(v1.rules.find(({ kind }) => kind === 'batch_share').comparator, 'ge');
  assert.equal(v2.rules.find(({ kind }) => kind === 'batch_share').tolerance, 0.05);
});

test('inverted or incompatible measurements and conflicting shares are diagnosed before archive', async (t) => {
  const root = await archiveDirectory(t);
  const share = (id, comparator, targetShare) => ({ id, kind: 'batch_share', label: id, tendencyId: doctor.id, comparator, targetShare });
  const cases = [
    [[diameter(31, 18)], 'inverted_measurement_interval'],
    [[diameter(18, 31, { lowerUnit: 'px' })], 'incompatible_measurement_unit'],
    [[share('lower-share', 'ge', 0.72), share('upper-share', 'le', 0.32)], 'incompatible_requirements'],
  ];
  for (const [requirements, code] of cases) {
    const { snapshot, event } = confirmed([literature, doctor], { values: { requirements } });
    const result = await buildModel(snapshot, { pi: false, artifactDirectory: root, confirmationEvent: event });
    assert.equal(result.modelValid, false);
    assert.equal(result.artifact, undefined);
    assert.ok(result.diagnostics.some((item) => item.code === code));
    assert.ok(result.rules.some((rule) => rule.tendencyId === doctor.id && rule.kind === 'preserve_finding'));
    if (code !== 'incompatible_requirements') assert.equal(result.model.externalObservations.length, 0);
  }
  assert.deepEqual(await readdir(root), []);
});

test('unknown task text and biological source remain unresolved alongside independently usable criteria', async () => {
  const biological = { ...user, id: 'bio-source', originalText: '病灶的基因突变率升高。', tags: ['生物学特征'] };
  const text = '病灶呈椭圆形或分叶状，边界清楚，未见毛刺，但可能分叶。让输出附带未经定义的分数。';
  const draft = await proposeRequirements({ text, tendencies: [doctor, biological] }, { mode: 'fixture', pi: false });
  assert.ok(draft.requirements.some(({ kind, requestQuote }) => kind === 'clarify' && requestQuote === '让输出附带未经定义的分数'));
  const { snapshot, event } = confirmed([doctor, biological], { values: { requestText: text } });
  const result = await buildModel(snapshot, { pi: false, confirmationEvent: event });
  assert.equal(result.modelValid, false);
  assert.equal(result.capabilityStatus, 'unsupported');
  assert.ok(result.diagnostics.some(({ code, requestQuote }) => code === 'unresolved_request_clause' && requestQuote === '让输出附带未经定义的分数'));
  assert.ok(result.diagnostics.some(({ code, tendencyId }) => code === 'finding_not_observable' && tendencyId === biological.id));
  assert.equal(result.tendencies.find(({ tendencyId }) => tendencyId === doctor.id).status, 'rules_available');
  assert.equal(result.tendencies.find(({ tendencyId }) => tendencyId === biological.id).status, 'needs_clarification');
});

test('an explicit strength criterion changes the rules and archive identity when the formula stays the same', async (t) => {
  const root = await archiveDirectory(t);
  const strength = { id: 'strong-round', kind: 'strengthen_finding', label: '工程圆形程度比较', tendencyId: user.id };
  const text = '强化同一病灶的圆形征象。';
  const request = await proposeRequirements({ text, tendencies: [user] }, { pi: false, mode: 'fixture' });
  assert.equal(request.requirements[0].kind, 'strengthen_finding');
  const preliminary = confirmed([user], { values: { requestText: text, requirements: [strength] } });
  const incomplete = await buildModel(preliminary.snapshot, { pi: false, confirmationEvent: preliminary.event });
  assert.equal(incomplete.modelValid, false);
  assert.ok(incomplete.diagnostics.some(({ code }) => code === 'imaging_criterion_required'));

  const versions = [];
  for (const [revision, gain] of [[2, '一级'], [3, '两级']]) {
    const criterion = `按同一窗设比较原图和候选图的同一病灶轮廓，按已确认的工程量表判读接近圆形的程度，候选至少提升${gain}。`;
    const { snapshot, event } = confirmed([user], { revision, values: { requestText: text, requirements: [{ ...strength, criterion }] } });
    const result = await buildModel(snapshot, { pi: false, artifactDirectory: root, confirmationEvent: event });
    assert.equal(result.modelValid, true, JSON.stringify(result.diagnostics));
    assert.equal(result.rules.find(({ kind }) => kind === 'strengthen_finding').review.criterion, criterion);
    assert.equal(result.rules.find(({ kind }) => kind === 'strengthen_finding').baseline, 'compare_source_and_candidate_under_same_review_conditions');
    versions.push(result.artifact);
  }
  assert.equal(versions[0].modelHash, versions[1].modelHash);
  assert.notEqual(versions[0].version, versions[1].version);
  const [a, b] = await Promise.all(versions.map(({ version }) => loadT2Case(root, version)));
  assert.notEqual(a.context.verificationRules.revision, b.context.verificationRules.revision);
});

test('missing spacing and an unsupported modality reflect material status separately from a valid interval', async () => {
  for (const [patch, capability, material, code] of [
    [{ pixelSpacingMm: undefined }, 'pending', 'missing_reference_inputs', 'incomplete_reference'],
    [{ modality: 'MRI' }, 'unsupported', 'out_of_scope', 'inapplicable_reference'],
  ]) {
    const { snapshot, event } = confirmed([literature], { values: { requirements: [diameter(12.5, 15.25)], references: [referenceFor(literature, patch)] } });
    const result = await buildModel(snapshot, { confirmationEvent: event, pi: false });
    assert.equal(result.modelValid, true, JSON.stringify(result.diagnostics));
    assert.equal(result.capabilityStatus, capability);
    assert.equal(result.tendencies[0].materialStatus, material);
    assert.ok(result.diagnostics.some((item) => item.code === code));
  }
});

test('individual sources and a voluntarily adopted case-location rewrite remain traceable', async () => {
  for (const source of evidence) {
    const { snapshot } = confirmed([source], { values: { requirements: source === literature ? [diameter(14, 20)] : [] } });
    const result = await buildModel(snapshot, { pi: false });
    assert.equal(result.modelValid, true, JSON.stringify(result.diagnostics));
    assert.deepEqual(result.tendencies[0].sourceRef, source.sourceRef);
    assert.equal(result.tendencies[0].sourceType, source.sourceType);
    assert.equal(result.tendencies[0].originalText, source.originalText);
  }
  const caseTendency = makeManualTendency({ sourceType: 'doctor', sourceRef: '合成病例讨论',
    text: '本例右肺上叶结节边缘呈分叶状。', fixture: true, modality: 'CT' });
  assert.equal(caseTendency.locationSuggestion.status, 'proposed');
  const original = confirmed([caseTendency]);
  const chosen = confirmed([caseTendency], { revision: 2, values: { tendencyDecisions: [{ tendencyId: caseTendency.id,
    selected: true, applyRewrite: true, text: caseTendency.locationSuggestion.suggestedText }] } });
  const [baseline, rewritten] = await Promise.all([original, chosen].map(({ snapshot }) => buildModel(snapshot, { pi: false })));
  assert.equal(rewritten.modelValid, true, JSON.stringify(rewritten.diagnostics));
  assert.equal(baseline.tendencies[0].adoptedText, caseTendency.originalText);
  assert.equal(rewritten.tendencies[0].adoptedText, '结节边缘呈分叶状。');
  assert.equal(rewritten.tendencies[0].originalText, caseTendency.originalText);
  assert.equal(rewritten.tendencies[0].tendencyId, baseline.tendencies[0].tendencyId);
  assert.notEqual(rewritten.tendencies[0].tendencyVersion, baseline.tendencies[0].tendencyVersion);
});

test('binding checks reject altered snapshots, unprocessed defaults, and formal inputs without the matching event', async () => {
  const pureSource = { ...user, provenance: { fixture: false }, sourceRef: { locator: '工程验证专用源' } };
  const { snapshot, event } = confirmed([pureSource], { taskPatch: { mode: 'real' }, values: {
    references: [referenceFor(pureSource, { imageRef: 'reference:image', annotationRef: 'reference:annotation' })],
  } });
  const missing = await buildModel(snapshot, { pi: false });
  assert.equal(missing.diagnostics[0].code, 'confirmation_event_required');
  const mismatch = await buildModel(snapshot, { pi: false, confirmationEvent: { ...event, config_revision: 2 } });
  assert.equal(mismatch.diagnostics[0].code, 'confirmation_event_mismatch');
  const altered = structuredClone(snapshot);
  altered.confirmed_values.targetCount += 1;
  const rejected = await buildModel(altered, { pi: false, confirmationEvent: event });
  assert.equal(rejected.diagnostics[0].code, 'config_digest_mismatch');
  const noSchema = structuredClone(snapshot);
  delete noSchema.schema_version;
  noSchema.config_digest = snapshotDigest(noSchema);
  assert.equal((await buildModel(noSchema, { pi: false })).diagnostics[0].code, 'confirmed_snapshot_required');
  const pending = confirmed([user], { values: { defaults: initialValues().defaults } });
  assert.equal((await buildModel(pending.snapshot, { pi: false })).diagnostics[0].code, 'unresolved_default');
});

async function controlledProvider(t, respond) {
  const requests = [];
  const server = createServer(async (request, response) => {
    try {
      assert.equal(request.url, '/v1/chat/completions');
      assert.equal(request.headers.authorization, 'Bearer t2-loopback');
      const data = [];
      for await (const chunk of request) data.push(chunk);
      const payload = JSON.parse(Buffer.concat(data));
      assert.equal(payload.model, 't2-controlled-test');
      assert.equal(payload.stream, true);
      assert.equal(payload.tools, undefined);
      const message = payload.messages.find(({ role }) => role === 'user');
      const text = typeof message.content === 'string' ? message.content : message.content.map((part) => part.text).join('');
      const input = JSON.parse(text.split('\n\nTask data (JSON):\n').at(-1));
      requests.push(input);
      const answer = respond(input);
      const send = (delta, finish_reason) => response.write(`data: ${JSON.stringify({ id: 't2-controlled', object: 'chat.completion.chunk', created: 0,
        model: payload.model, choices: [{ index: 0, delta, finish_reason }] })}\n\n`);
      response.writeHead(200, { 'Content-Type': 'text/event-stream' });
      send({ role: 'assistant', content: JSON.stringify(answer) }, null);
      send({}, 'stop');
      response.end('data: [DONE]\n\n');
    } catch (error) {
      requests.push({ fixtureProviderError: error.message });
      response.writeHead(400).end();
    }
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => { server.closeAllConnections(); server.close(); });
  return { requests, options: { mode: 'fixture', pi: { mode: 'controlled', baseUrl: `http://127.0.0.1:${server.address().port}/v1`,
    modelId: 't2-controlled-test', timeoutMs: 4000 } } };
}

test('real Pi 1.4.0 SDK uses the controlled HTTP provider for structured suggestions and immutable verification planning', async (t) => {
  const candidate = makeManualTendency({ sourceType: 'doctor', sourceRef: '工程位置样例',
    text: '本例右肺上叶结节边缘呈分叶状。', fixture: true, modality: 'CT' });
  const { requests, options } = await controlledProvider(t, (input) => {
    if (input.clauses) return {
      requirements: [], fields: [{ clauseId: input.clauses[0].id, name: 'trainingModel', value: 'ViT-B/16' }], unresolved: [],
      locationSuggestions: [{ tendencyId: candidate.id, originalText: candidate.originalText, suggestedText: '结节边缘呈分叶状。' }],
    };
    const operationByKind = { measurement_range: 'bound_measured_candidate_length', preserve_finding: 'review_complete_finding' };
    return { binding: input.binding, deformation: 'local_deformation', deliveryObjective: 'minimize_delivery_shortfall',
      interpretations: input.tendencies.map(({ tendencyId, tendencyVersion, originalText, adoptedText, ruleIds }) => ({
        tendencyId, tendencyVersion, originalText, adoptedText, focus: [originalText],
        checks: ruleIds.map((ruleId) => ({ ruleId, operation: operationByKind[input.rules.find(({ id }) => id === ruleId).kind] })),
      })) };
  });
  const draft = await proposeRequirements({ text: '训练模型为 ViT-B/16。', tendencies: [candidate] }, options);
  assert.equal(draft.configPatch.trainingModel, 'ViT-B/16');
  assert.equal(draft.locationSuggestions[0].originalText, candidate.originalText);
  assert.equal(draft.locationSuggestions[0].suggestedText, '结节边缘呈分叶状。');
  assert.equal(draft.execution.mode, 'controlled_pi_sdk', JSON.stringify(requests));
  assert.equal(draft.execution.pi.sdkVersion, '1.4.0');
  assert.equal(draft.execution.pi.assistantRequests, 1);
  const { snapshot, event } = confirmed([doctor, literature], { values: { requirements: [diameter(18, 24)] } });
  const result = await buildModel(snapshot, { ...options, confirmationEvent: event });
  assert.equal(result.modelValid, true, JSON.stringify(result.diagnostics));
  assert.equal(result.engineeringOnly, true);
  assert.equal(result.execution.mode, 'controlled_pi_sdk', JSON.stringify(requests));
  assert.equal(result.execution.pi.costStatus, 'local_controlled_no_paid_call');
  assert.equal(result.rules.find(({ kind }) => kind === 'measurement_range').interval.upper, 24);
  assert.deepEqual(result.model.tendencies[0].verificationPlan.exactFocusQuotes, [doctor.originalText]);
  assert.equal(result.model.tendencies[0].verificationPlan.checks[0].operation, 'review_complete_finding');
  assert.equal(requests.length, 2);
});

test('a controlled provider cannot alter the bound task, interval or shares', async (t) => {
  const { options } = await controlledProvider(t, (input) => ({ binding: { ...input.binding, revision: 99 },
    deformation: 'local_deformation', deliveryObjective: 'minimize_delivery_shortfall', interpretations: [],
    targetCount: 999, interval: [1, 2], targetShare: 0.99,
  }));
  const { snapshot, event } = confirmed([literature, doctor], { values: { requirements: [diameter(18, 24)],
    distribution: { tendencyId: doctor.id, targetShare: 0.37, comparator: 'ge' } } });
  const result = await buildModel(snapshot, { ...options, confirmationEvent: event });
  assert.equal(result.execution.mode, 'offline_deterministic');
  assert.equal(result.execution.pi.status, 'rejected_output');
  assert.equal(result.modelValid, true);
  assert.equal(result.model.objectives.delivery.target, 7);
  assert.equal(result.rules.find(({ kind }) => kind === 'measurement_range').interval.upper, 24);
  assert.equal(result.rules.find(({ kind }) => kind === 'batch_share').targetShare, 0.37);
});
