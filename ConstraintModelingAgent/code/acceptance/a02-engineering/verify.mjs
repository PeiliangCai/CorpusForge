import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { once } from 'node:events';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { basename, join } from 'node:path';
import { parseArgs } from 'node:util';
import { readHandoff, snapshotDigest } from '../../src/handoff.mjs';
import { createWorkbenchServer } from '../../src/server.mjs';
import { loadT2Case, trueOptRelease } from '../../trueopt/adapter.mjs';
import { verifyBrowser } from './browser.mjs';

const previousExport = new URL('../../fixtures/evidence/development-reexport-verification.json', import.meta.url);
const fixturePath = new URL('./handoff.json', import.meta.url);
const reportPath = new URL('./report.json', import.meta.url);
const actor = 'A02 工程复验操作者';
const defaultDecision = { id: 'augmentation-mode', status: 'accepted' };
const diameterSource = '同一病灶呈椭圆形，边界清楚，最大轴位长径以毫米为单位测量。';
const requirementV1 = '候选同一病灶最大轴位长径为 6 至 9 毫米。目标交付 5 组图文对。累计候选上限 12。';
const requirementV2 = '候选同一病灶最大轴位长径为 10 至 14 毫米。目标交付 8 组图文对。累计候选上限 18。符合该完整倾向的入选图文对占比至少为 60%。';
const jointSource = '椭圆形，边界清楚。';
const jointRequest = '保留同一病灶呈椭圆形与边界清楚。目标交付 2 组图文对。累计候选上限 5。';
const sha256 = (value) => createHash('sha256').update(value).digest('hex');
const taskPath = ({ task }) => '/api/tasks/' + task.id;

async function openWorkbench(database, artifactDirectory) {
  const { server } = createWorkbenchServer({ database, modelingOptions: { artifactDirectory } });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const origin = 'http://127.0.0.1:' + server.address().port;
  async function call(method, path, body, expected = 200) {
    const raw = Buffer.isBuffer(body);
    const response = await fetch(origin + path, {
      method, body: raw ? body : JSON.stringify(body),
      headers: body === undefined ? {} : { 'content-type': raw ? 'application/gzip' : 'application/json' },
      signal: AbortSignal.timeout(20_000),
    });
    const bytes = Buffer.from(await response.arrayBuffer());
    const value = JSON.parse(bytes);
    assert.equal(response.status, expected, `${method} ${path} ${JSON.stringify(value).slice(0, 550)}`);
    return { value, bytes, headers: response.headers };
  }
  return { origin, call, close: () => new Promise((done, fail) => server.close((error) => error ? fail(error) : done())) };
}

async function createTask(call, taskType, mode, requestText = '') {
  return (await call('POST', '/api/tasks', { taskType, mode, requestText }, 201)).value;
}

async function addSource(call, draft, sourceType, text, locator) {
  return (await call('POST', taskPath(draft) + '/sources', {
    revision: draft.revision, sourceType, text, sourceRef: { locator, uri: 'fixture://a02/' + sourceType + '/' + draft.revision },
    context: { text: 'A02 工程单切片合成描写' },
    modality: 'CT', diseaseOrLesion: '合成结节', sequenceOrPhase: '单张轴位切片',
  })).value;
}

async function save(call, draft, config) {
  return (await call('PUT', taskPath(draft), { revision: draft.revision, config })).value;
}

async function propose(call, draft) {
  return (await call('POST', taskPath(draft) + '/proposal', { revision: draft.revision })).value;
}

async function confirm(call, draft, expected = 200, acknowledge = true) {
  return (await call('POST', taskPath(draft) + '/confirm', { revision: draft.revision, actor, acknowledge }, expected)).value;
}

async function createFixture(call, taskType, requestText, sourceType, text) {
  let draft = await createTask(call, taskType, 'fixture', requestText);
  draft = await addSource(call, draft, sourceType, text, taskType + '记录');
  const tendency = draft.tendencies[0];
  draft = await save(call, draft, {
    readingInput: '合成轴位 CT 单切片与标注', readingOutput: '合成图文对', trainingModel: '工程对照模型',
    references: [{
      id: 'A02-1', imageRef: 'fixture://a02/slice/1', annotationRef: 'fixture://a02/mask/1', lesionRef: 'A02-L1',
      modality: 'CT', cancerType: '合成结节', scope: '单张轴位切片', pixelSpacingMm: [0.7, 0.7],
      applicableTendencyIds: [tendency.id],
    }],
  });
  return { draft, tendency };
}

async function preflight(call, version, requestKey) {
  const run = (await call('POST', taskPath(version) + '/runs', { snapshot: version.snapshot, purpose: 'preflight', requestKey })).value;
  assert.equal(run.status, 'completed', JSON.stringify(run.diagnostic));
  assert.equal(run.result.engineeringOnly, true);
  assert.equal(run.result.execution.mode, 'offline_deterministic');
  assert.equal(run.generation_ready, false);
  return run;
}

function assertRuleSource(rule, tendency) {
  assert.equal(rule.tendencyId, tendency.id);
  assert.match(rule.tendencyVersion, /^[0-9a-f]{64}$/u);
  assert.equal(rule.sourceType, tendency.sourceType);
  assert.equal(rule.originalText, tendency.originalText);
  assert.equal(rule.adoptedText, tendency.originalText);
  assert.deepEqual(rule.sourceRef, tendency.sourceRef);
  assert.deepEqual(rule.sourceContext, tendency.context);
  assert.deepEqual(rule.sourceApproval, tendency.approval);
  assert.equal(rule.applicability.sameLesion, true);
}

async function importArchive(call, draft, filename) {
  const bytes = await readFile(filename);
  const path = taskPath(draft) + `/imports?revision=${draft.revision}&name=${encodeURIComponent(basename(filename))}`;
  const imported = (await call('POST', path, bytes)).value;
  assert.equal(imported.imports[0].source_digest, sha256(bytes));
  return imported;
}

function assertImported(draft, expectedPrimary, expectedBackground, expectedEmpty) {
  const [summary] = draft.imports;
  const errors = summary.diagnostics.filter(({ severity }) => severity === 'error').length;
  const emptyDocuments = summary.documents.filter(({ status, emptyReason }) => status === 'empty' && emptyReason === 'no_retained_records').length;
  assert.deepEqual([draft.tendencies.length, draft.background.length, emptyDocuments, errors],
    [expectedPrimary, expectedBackground, expectedEmpty, 0]);
  for (const source of [...draft.tendencies, ...draft.background]) {
    assert.equal(source.sourceType, 'literature');
    assert.equal(source.provenance.engineeringOnly, false);
    assert.equal(source.approval.medicalQualityApproved, false);
    assert.equal(source.retention.status, 'kept');
    assert.equal(source.retention.reviewStatus, 'retained_unconfirmed');
    assert.ok(source.sourceRef.recordVersion);
    assert.ok(source.sourceRef.textVersion);
    assert.match(source.sourceRef.sourceRecordSha256, /^[0-9a-f]{64}$/u);
    assert.ok(source.originalFragments.length > 0);
    for (const fragment of source.originalFragments) {
      assert.ok(fragment.exact_quote);
      assert.ok(Number.isInteger(fragment.physical_page) && fragment.physical_page > 0);
      assert.ok(fragment.block_id && Number.isInteger(fragment.start) && fragment.end > fragment.start);
    }
  }
  return { documents: summary.documents.map(({ documentId, status, importedCount }) => ({ documentId, status, importedCount })),
    primary: draft.tendencies.length, background: draft.background.length, emptyDocuments, errors, sha256: summary.source_digest };
}

async function verifyT1(call, batchFile, singleFile, checks) {
  const reference = JSON.parse(await readFile(previousExport, 'utf8'));
  const realDraft = await createTask(call, 'T1 开发批次接收', 'real');
  const imported = await importArchive(call, realDraft, batchFile);
  const batch = assertImported(imported, 24, 4, 1);
  assert.equal(imported.imports[0].batchId, reference.batch.batch_id);
  assert.deepEqual(Object.fromEntries(batch.documents.map(({ documentId, importedCount }) => [documentId, importedCount])),
    { L01: 2, L05: 0, L07: 26 });
  checks.t1BatchHttp = { ...batch, sameBytesAsPriorExport: batch.sha256 === reference.batch.observed_archive_sha256 };
  if (singleFile) {
    const singleDraft = await createTask(call, 'T1 开发单篇接收', 'real');
    const single = assertImported(await importArchive(call, singleDraft, singleFile), 22, 4, 0);
    assert.deepEqual(single.documents, [{ documentId: 'L07', status: 'imported', importedCount: 26 }]);
    checks.t1SingleHttp = { ...single, sameBytesAsPriorExport: single.sha256 === reference.l07.observed_archive_sha256 };
  }

  let mixed = await createTask(call, '三类来源同版选择', 'fixture', '保留已选的完整倾向。');
  mixed = await importArchive(call, mixed, batchFile);
  const original = mixed.tendencies[0];
  mixed = await addSource(call, mixed, 'doctor', jointSource, 'A02 工程医生记录');
  mixed = await addSource(call, mixed, 'user', diameterSource, 'A02 工程用户记录');
  mixed = await save(call, mixed, {
    tendencyDecisions: mixed.tendencies.map(({ id, sourceType }) => ({ tendencyId: id, selected: sourceType !== 'literature' || id === original.id })),
    defaultDecisions: [defaultDecision],
  });
  const { snapshot } = await confirm(call, mixed);
  assert.deepEqual(snapshot.tendencies.map(({ sourceType }) => sourceType).sort(), ['doctor', 'literature', 'user']);
  assert.deepEqual(snapshot.tendencies.find(({ id }) => id === original.id), original);
  assert.equal(snapshot.unselected_tendencies.length, 23);
  assert.equal(snapshot.background.length, 4);
  checks.threeSourceSelection = { types: ['doctor', 'literature', 'user'], selected: 3, unselected: 23,
    background: 4, literatureApproval: original.approval.medicalQualityApproved };
}

function boundValues(model, symbol) {
  const { data, expressions } = model.algebraicModel;
  return data.filter(({ targetSymbolId }) => targetSymbolId === symbol).map(({ value }) => {
    const expression = expressions.find(({ id }) => id === value);
    assert.equal(expression.kind, 'number');
    return Number(expression.value);
  });
}

function assertQuantitative(run, tendency, lower, upper, target, cap, share) {
  assert.equal(run.result.modelValid, true, JSON.stringify(run.result.diagnostics));
  assert.equal(run.result.capabilityStatus, 'pending');
  const { model, rules } = run.result;
  const interval = rules.find(({ kind }) => kind === 'measurement_range');
  assertRuleSource(interval, tendency);
  assert.deepEqual(interval.interval, { lower, upper, unit: 'mm', closed: true });
  assert.equal(interval.observation.symbolId, 'observedAxialDiameter');
  assert.ok(interval.observation.requiredInputs.includes('candidatePixelSpacingMm'));
  assert.equal(interval.observation.sourceMustMeetTargetRange, false);
  assert.equal(interval.algebraicConstraints.length, 2);
  const algebra = model.algebraicModel;
  assert.deepEqual(algebra.variables.map(({ id }) => id), ['localDeformation']);
  assert.deepEqual(interval.algebraicConstraints.map((id) => algebra.constraints.find((row) => row.id === id).relation), ['le', 'le']);
  assert.deepEqual(boundValues(model, 'diameterLower'), [lower]);
  assert.deepEqual(boundValues(model, 'diameterUpper'), [upper]);
  assert.deepEqual(boundValues(model, 'targetPairs'), [target]);
  assert.deepEqual(boundValues(model, 'candidateCap'), [cap]);
  assert.equal(model.objectives.delivery.target, target);
  assert.equal(model.objectives.delivery.maximumCumulativeCandidates, cap);
  assert.equal(algebra.objective.sense, 'min');
  const batch = rules.find(({ kind }) => kind === 'batch_share');
  if (share !== undefined) {
    assertRuleSource(batch, tendency);
    assert.equal(batch.targetShare, share);
    assert.equal(batch.comparator, 'ge');
    assert.equal(batch.emptySet, 'undefined');
    assert.ok(batch.membershipRuleIds.includes(interval.id));
    assert.ok(batch.membershipRuleIds.includes(rules.find(({ kind }) => kind === 'preserve_finding').id));
    assert.deepEqual(boundValues(model, 'targetShare'), [share]);
    const boundary = algebra.constraints.find(({ id }) => batch.algebraicConstraints.includes(id) && id.startsWith('selectedShareBoundary'));
    assert.equal(boundary.relation, 'ge');
    assert.equal(boundary.where, batch.algebraicGuard);
  } else {
    assert.equal(batch, undefined);
    assert.deepEqual(boundValues(model, 'targetShare'), []);
  }
}

async function verifyRevisions(call, checks) {
  const { draft, tendency } = await createFixture(call, 'A02 两版定量与分布', requirementV1, 'user', diameterSource);
  const path = taskPath(draft);
  const proposed = await propose(call, draft);
  assert.equal(proposed.proposalDiagnostics.filter(({ severity }) => severity === 'error').length, 0);
  const noDefault = await confirm(call, proposed, 422);
  assert.equal(noDefault.code, 'configuration_incomplete');
  assert.ok(noDefault.details.some(({ code, defaultId }) => code === 'unresolved_default' && defaultId === defaultDecision.id));
  const saved = await save(call, proposed, { defaultDecisions: [defaultDecision] });
  assert.equal((await confirm(call, saved, 422, false)).code, 'confirmation_required');
  const v1 = await confirm(call, saved);
  assert.equal(v1.confirmation.type, 'fixture_preflight_confirmed');
  assert.deepEqual(v1.snapshot.confirmation_event_refs, [v1.confirmation.id]);
  assert.equal(v1.snapshot.confirmed_values.augmentationMode, 'preserve_finding');
  assert.equal(v1.snapshot.confirmed_values.defaults.find(({ id }) => id === defaultDecision.id).status, 'accepted');
  const first = await preflight(call, v1, 'a02-v1');
  assertQuantitative(first, tendency, 6, 9, 5, 12);

  const edited = await save(call, v1, { requestText: requirementV2 });
  assert.equal(edited.snapshot, null);
  assert.deepEqual(edited.config.requirements, v1.config.requirements);
  const reproposed = await propose(call, edited);
  assert.deepEqual(reproposed.proposalConflicts, []);
  assert.deepEqual(reproposed.config.requirements.map(({ kind }) => kind), ['measurement_range', 'batch_share']);
  const v2 = await confirm(call, reproposed);
  const second = await preflight(call, v2, 'a02-v2');
  assertQuantitative(second, tendency, 10, 14, 8, 18, 0.6);
  for (const field of ['config_digest', 'model_version', 'rules_version']) assert.notEqual(first.binding[field], second.binding[field]);
  assert.notEqual(v1.confirmation.id, v2.confirmation.id);
  assert.equal(v1.task.id, v2.task.id);
  assert.equal(first.binding.evidence_version, second.binding.evidence_version);
  assert.equal(v1.snapshot.tendencies[0].originalText, v2.snapshot.tendencies[0].originalText);
  const describe = (run) => ({ revision: run.config_revision, constraintKinds: run.result.rules.map(({ kind }) => kind),
    interval: run.result.rules.find(({ kind }) => kind === 'measurement_range').interval,
    delivery: run.result.model.objectives.delivery });
  checks.naturalLanguageRevisions = { offlineMode: first.result.execution.mode,
    v1: { ...describe(first), requestText: requirementV1 },
    v2: { ...describe(second), requestText: requirementV2, share: { comparator: 'ge', fraction: 0.6 } },
    modelAndRulesRevised: true };

  const stale = (await call('POST', path + '/runs', { snapshot: v1.snapshot, purpose: 'preflight', requestKey: 'stale-new-run' }, 409)).value;
  assert.equal(stale.code, 'stale_revision');
  const changed = structuredClone(v2.snapshot);
  changed.confirmed_values.targetCount = 9;
  changed.config_digest = snapshotDigest(changed);
  const mismatch = (await call('POST', path + '/runs', { snapshot: changed, purpose: 'preflight', requestKey: 'altered' }, 422)).value;
  assert.equal(mismatch.code, 'snapshot_mismatch');
  const formal = (await call('POST', path + '/runs', { snapshot: v2.snapshot, purpose: 'modeling', requestKey: 'formal' }, 422)).value;
  assert.equal(formal.code, 'run_mode_mismatch');
  const dispatch = (await call('GET', path + '/handoffs/' + second.id + '?purpose=dispatch', undefined, 422)).value;
  assert.equal(dispatch.code, 'generation_not_ready');
  checks.confirmationAndDispatch = { pendingDefault: noDefault.code, missingAcknowledgement: 'confirmation_required',
    staleSnapshot: stale.code, modifiedSnapshotWithNewDigest: mismatch.code, formalFixtureRun: formal.code, fixtureDispatch: dispatch.code };

  const oldDownload = await call('GET', path + '/handoffs/' + first.id + '?purpose=review');
  const download = await call('GET', path + '/handoffs/' + second.id + '?purpose=preflight');
  assert.match(download.headers.get('content-disposition'), /^attachment; filename="t2-preflight-/u);
  const t3 = readHandoff(download.bytes, { consumer: 'T3', purpose: 'preflight' });
  const t4 = readHandoff(download.bytes, { consumer: 'T4', purpose: 'preflight', expectedBinding: second.binding });
  assert.deepEqual(t3.binding, t4.binding);
  assert.deepEqual(t3.model, t4.model);
  assert.deepEqual(t3.rules, t4.rules);
  assert.deepEqual(t3.snapshot.tendencies, [tendency]);
  assert.deepEqual(t3.snapshot, t4.snapshot);
  for (const field of ['config_digest', 'evidence_version', 'model_version', 'rules_version', 'bundle_digest']) {
    assert.match(t4.binding[field], /^[0-9a-f]{64}$/u);
  }
  const boundRules = t4.rules.filter(({ tendencyId }) => tendencyId === tendency.id);
  assert.equal(boundRules.length, 3);
  for (const rule of boundRules) assertRuleSource(rule, tendency);
  assert.equal(t4.model.tendencies[0].tendencyVersion, boundRules[0].tendencyVersion);
  assert.ok(boundRules.every(({ tendencyVersion }) => tendencyVersion === boundRules[0].tendencyVersion));
  assert.equal(t4.model.binding.digest, t4.binding.config_digest);
  assert.equal(t4.binding.config_revision, v2.revision);
  assert.equal(t4.generationReady, false);
  assert.throws(() => readHandoff(download.bytes, { consumer: 'T3', purpose: 'dispatch' }), { code: 'handoff_purpose_mismatch' });
  assert.throws(() => readHandoff(download.bytes, { consumer: 'T4', expectedBinding: first.binding }), { code: 'handoff_binding_mismatch' });
  const alteredHandoff = structuredClone(download.value);
  alteredHandoff.artifacts.rules[1].sourceRef.locator = '篡改的定位';
  assert.throws(() => readHandoff(alteredHandoff, { consumer: 'T4' }), { code: 'invalid_handoff' });
  checks.sameVersionReaders = { consumers: ['T3', 'T4'], binding: t4.binding, mode: 'fixture', purpose: t4.purpose,
    tendencyVersion: boundRules[0].tendencyVersion, fullySourcedRules: boundRules.length,
    oldBindingRejected: true, modifiedSourceRejected: true };
  return { v1, v2, first, second, oldDownload, download };
}

async function verifyArchiveAndHistory(call, artifactDirectory, revisions, checks) {
  const { v1, first, second, oldDownload } = revisions;
  const old = await call('GET', taskPath(v1) + '/handoffs/' + first.id + '?purpose=review');
  assert.deepEqual(old.bytes, oldDownload.bytes);
  const oldView = readHandoff(old.bytes, { consumer: 'T4', expectedBinding: first.binding });
  assert.deepEqual(oldView.rules.find(({ kind }) => kind === 'measurement_range').interval,
    { lower: 6, upper: 9, unit: 'mm', closed: true });
  const oldConfig = (await call('GET', taskPath(v1) + '?revision=' + v1.revision)).value;
  assert.equal(oldConfig.readOnly, true);
  assert.deepEqual(oldConfig.confirmation, v1.confirmation);
  const versions = [];
  for (const run of [first, second]) {
    const { artifact: ref, model, rules } = run.result;
    const archive = await loadT2Case(artifactDirectory, ref.version);
    assert.deepEqual(archive.artifact.document, model.algebraicModel);
    assert.equal(archive.artifact.latex, model.algebraicProjection.latex);
    assert.match(archive.artifact.latex, /\\begin\{/u);
    assert.equal(archive.artifact.manifest.modelHash, ref.modelHash);
    assert.equal(ref.modelHash, model.algebraicProjection.modelHash);
    assert.deepEqual(archive.context.requirementSnapshot, run.snapshot);
    assert.equal(archive.context.verificationRules.revision, run.binding.rules_version);
    assert.deepEqual(archive.context.verificationRules.rules, rules);
    assert.deepEqual(archive.context.evidence, run.snapshot.tendencies);
    versions.push({ revision: run.config_revision, archiveVersion: ref.version, modelHash: ref.modelHash,
      rulesVersion: archive.context.verificationRules.revision,
      jsonBytes: Buffer.byteLength(JSON.stringify(archive.artifact.document)), latexBytes: Buffer.byteLength(archive.artifact.latex) });
  }
  assert.notEqual(versions[0].modelHash, versions[1].modelHash);
  checks.archiveAndOldCandidate = { workbenchReopened: true, oldReviewPacketByteIdentical: true, oldIntervalMm: [6, 9],
    originalConfirmationRetrieved: true, versions };
}

async function verifyJointAndRecheck(call, checks) {
  const { draft, tendency } = await createFixture(call, 'A02 同病灶联合征象', jointRequest, 'doctor', jointSource);
  const path = taskPath(draft);
  const proposed = await propose(call, draft);
  const v1 = await confirm(call, await save(call, proposed, { defaultDecisions: [defaultDecision] }));
  const initial = await preflight(call, v1, 'a02-joint');
  assert.equal(initial.result.modelValid, true, JSON.stringify(initial.result.diagnostics));
  const jointRules = initial.result.rules.filter(({ tendencyId }) => tendencyId === tendency.id);
  assert.equal(jointRules.length, 1);
  const [rule] = jointRules;
  assertRuleSource(rule, tendency);
  assert.equal(rule.kind, 'preserve_finding');
  assert.equal(rule.status, 'ready_for_independent_review');
  assert.equal(rule.review.wholeStatement, true);
  assert.deepEqual(rule.review.observableChecks.map(({ concept }) => concept).sort(), ['clear_margin', 'oval_shape']);
  assert.deepEqual(rule.outcomes, ['pass', 'fail', 'needs_review']);

  const candidateRef = 'fixture://a02/candidate/joint-1';
  const submitted = {
    revision: v1.revision, generationRunId: initial.id, reviewedRunId: initial.id, candidateRef,
    reportRef: 'fixture://a02/report/joint-1', tendencyId: tendency.id, originalText: jointSource,
    rulesVersion: initial.binding.rules_version, ruleId: rule.id,
    difference: '两个核验项需要同一窗设与同一轮廓，作为候选可判读条件明确记录。',
  };
  const bad = (await call('POST', path + '/feedback', { ...submitted, originalText: '椭圆形。' }, 422)).value;
  assert.equal(bad.code, 'feedback_binding_mismatch');
  const returned = (await call('POST', path + '/feedback', submitted)).value;
  assert.equal(returned.intake_status, 'hold_requested');
  const feedbackDraft = (await call('GET', path)).value;
  assert.equal(feedbackDraft.confirmation, null);
  assert.equal(feedbackDraft.revision, returned.draft_revision);
  const criterion = '在同一原图及候选切片的同一病灶轮廓和相同窗设上判读椭圆形及清楚边界，两项均可判读才给出通过或不符。';
  const resolved = await save(call, feedbackDraft, {
    requirements: feedbackDraft.config.requirements.map((row) => ({ ...row, criterion })),
    feedbackResolutions: [{ feedbackId: returned.id, text: '将原图及候选的共同窗设与同一轮廓写入同条规则。' }],
  });
  const v2 = await confirm(call, resolved);
  const latest = await preflight(call, v2, 'a02-joint-rechecked');
  const nextRule = latest.result.rules.find(({ tendencyId }) => tendencyId === tendency.id);
  const recheck = path + '/feedback/' + returned.id + '/rechecks';
  const rebound = (await call('POST', recheck, { runId: latest.id })).value;
  assert.equal(rebound.status, 'awaiting_t4_review');
  assert.equal(rebound.candidate_ref, candidateRef);
  assert.deepEqual(rebound.generation_binding, initial.binding);
  assert.deepEqual(rebound.previous_review_binding, initial.binding);
  assert.deepEqual(rebound.recheck_binding, latest.binding);
  assert.deepEqual(rebound.previous_rules, jointRules);
  assert.deepEqual(rebound.new_rules, [nextRule]);
  assert.equal(nextRule.review.criterion, criterion);
  assertRuleSource(nextRule, tendency);
  assert.notEqual(latest.binding.rules_version, initial.binding.rules_version);
  const recorded = (await call('POST', recheck + '/' + rebound.id + '/reports', {
    reportRef: 'fixture://a02/report/recheck-1', outcome: 'rules_aligned', notes: '合成候选引用的规则文字复核。',
  })).value;
  assert.equal(recorded.binding.run_id, latest.id);
  assert.equal(recorded.mode, 'fixture');
  assert.equal(recorded.outcome, 'rules_aligned');
  const old = (await call('GET', path + '/handoffs/' + initial.id)).value;
  assert.deepEqual(old.artifacts.rules, initial.result.rules);
  checks.jointFindingAndRecheck = { original: jointSource, observableChecks: rule.review.observableChecks.map(({ concept }) => concept),
    sameLesionRuleCount: jointRules.length, hold: returned.intake_status, oldRunPreserved: true, originalReviewRevision: v1.revision,
    recheckRevision: v2.revision, reviewedOutcome: recorded.outcome, controlledCandidate: true };
}

async function verifyInvalid(call, checks) {
  const original = '同一病灶未见毛刺或增殖活跃。';
  const ambiguous = await createFixture(call, 'A02 否定与选择待澄清',
    '保留该完整倾向。目标交付 2 组图文对。累计候选上限 5。', 'doctor', original);
  const ambiguousDraft = await propose(call, ambiguous.draft);
  assert.ok(ambiguousDraft.config.requirements.some(({ kind }) => kind === 'clarify'));
  const confirmed = await confirm(call, await save(call, ambiguousDraft, { defaultDecisions: [defaultDecision] }));
  const unclearRun = await preflight(call, confirmed, 'a02-ambiguous');
  assert.equal(unclearRun.result.modelValid, false);
  assert.equal(unclearRun.result.capabilityStatus, 'unsupported');
  const unclearRule = unclearRun.result.rules.find(({ kind }) => kind === 'preserve_finding');
  assertRuleSource(unclearRule, ambiguous.tendency);
  assert.equal(unclearRule.status, 'needs_clarification');
  assert.equal(unclearRule.review.sourceLanguage.negationPresent, true);
  assert.equal(unclearRule.review.sourceLanguage.alternativePresent, true);
  assert.ok(unclearRule.diagnostics.includes('finding_not_observable'));
  checks.ambiguousFinding = { original, modelValid: false, status: unclearRule.status, capability: unclearRun.result.capabilityStatus,
    retainedNegationAndAlternative: true, diagnostics: unclearRule.diagnostics };

  const conflicting = await createFixture(call, 'A02 冲突长径',
    '候选同一病灶最大轴位长径为 6 至 9 毫米。候选同一病灶最大轴位长径为 10 至 14 毫米。目标交付 5 组图文对。累计候选上限 12。',
    'user', diameterSource);
  const conflictingDraft = await propose(call, conflicting.draft);
  const issue = 'conflicting_request_values';
  assert.ok(conflictingDraft.proposalDiagnostics.some(({ code, severity }) => code === issue && severity === 'error'));
  const conflictVersion = await confirm(call, await save(call, conflictingDraft, { defaultDecisions: [defaultDecision] }));
  const invalid = await preflight(call, conflictVersion, 'a02-conflict');
  assert.equal(invalid.result.modelValid, false);
  assert.ok(invalid.result.diagnostics.some(({ code, severity }) => code === issue && severity === 'error'));
  assert.equal(invalid.result.artifact, undefined);
  checks.conflictingIntervals = { intervalsMm: [[6, 9], [10, 14]], modelValid: false, diagnostic: issue, artifactPublished: false };
}

const { values: options } = parseArgs({
  options: { batch: { type: 'string' }, single: { type: 'string' }, 'browser-prefix': { type: 'string' },
    'browser-evidence': { type: 'string' }, 'write-evidence': { type: 'boolean' } },
});
if (!options.batch) {
  throw new Error('用法 node acceptance/a02-engineering/verify.mjs --batch <T1批量归档> [--single <T1单篇归档>] [--browser-prefix <临时浏览器依赖路径>] [--browser-evidence <截图目录>] [--write-evidence]');
}
if (options['browser-evidence'] && !options['browser-prefix']) throw new Error('--browser-evidence 需要同时提供 --browser-prefix。');

const directory = await mkdtemp(join(tmpdir(), 'corpusforge-a02-'));
const database = join(directory, 'workbench.sqlite');
const artifactDirectory = join(directory, 'artifacts');
const checks = {};
let app;
try {
  app = await openWorkbench(database, artifactDirectory);
  await verifyT1(app.call, options.batch, options.single, checks);
  const revisions = await verifyRevisions(app.call, checks);
  await verifyJointAndRecheck(app.call, checks);
  await verifyInvalid(app.call, checks);
  if (options['browser-prefix']) checks.browser = await verifyBrowser(app.origin, options['browser-prefix'], options['browser-evidence']);
  await app.close();
  app = undefined;
  app = await openWorkbench(database, artifactDirectory);
  await verifyArchiveAndHistory(app.call, artifactDirectory, revisions, checks);

  const bytes = Buffer.from(JSON.stringify(revisions.download.value, null, 2) + '\n');
  assert.deepEqual(readHandoff(bytes, { consumer: 'T3', purpose: 'preflight' }).binding, checks.sameVersionReaders.binding);
  assert.deepEqual(readHandoff(bytes, { consumer: 'T4', purpose: 'preflight' }).binding, checks.sameVersionReaders.binding);
  const report = {
    scope: 'T2 A02 工程复验及 T3、T4 最小读取入口。使用本机工作台的默认建模与证据模块。',
    observedAtUtc: new Date().toISOString(),
    environment: { node: process.version, workbenchEntry: 'createWorkbenchServer + loopback HTTP', database: '临时 SQLite',
      trueOpt: trueOptRelease.release, externalModelCalls: 0 },
    summary: { passed: Object.keys(checks).length, failed: 0,
      optionalChecksNotRun: [['t1SingleHttp', options.single], ['browser', options['browser-prefix']]]
        .filter(([, enabled]) => !enabled).map(([check]) => check) },
    checks,
    fixture: { file: 'acceptance/a02-engineering/handoff.json', archiveScope: '一条手工录入的合成用户原句、合成引用、第二版工程预检',
      fileSha256: sha256(bytes), written: Boolean(options['write-evidence']) },
    pending: [
      '由用户指定真实临床任务、增广素材和确认范围，验证真实 Pi 服务及相应自然语言覆盖。',
      'T3 真实生成与方法许可范围、T4 独立量测及规则复核、医学质量验证及完整 A02 业务验收。',
    ],
    rerun: {
      cwd: 'ConstraintModelingAgent/code/',
      dependencies: 'Node.js >= 22.19.0、Python 3、npm ci',
      t1ArchiveReexport: 'fixtures/evidence/development-reexport-verification.json',
      browserSetup: ['npm run build', 't2_a02_browser=$(mktemp -d)', 'npm install --no-audit --no-fund --prefix "$t2_a02_browser" playwright-core@1.65.1 @sparticuz/chromium@149.0.0'],
      command: 'TMPDIR="$t2_a02_browser" node acceptance/a02-engineering/verify.mjs --batch "$T2_A02_BATCH" --single "$T2_A02_SINGLE" --browser-prefix "$t2_a02_browser"',
      refreshReportAndFixture: '追加 --write-evidence 保存本次实测报告与第二版交接样例。',
      readerCommands: ['npm run handoff:read -- T3 acceptance/a02-engineering/handoff.json preflight',
        'npm run handoff:read -- T4 acceptance/a02-engineering/handoff.json preflight'],
      differingIdentifiers: '重跑生成新的任务、运行和确认编号。T1 重新导出的时间及选择事件也可使归档字节摘要变化。',
    },
  };
  if (options['write-evidence']) {
    await writeFile(fixturePath, bytes);
    await writeFile(reportPath, JSON.stringify(report, null, 2) + '\n');
  }
  console.log(JSON.stringify(report, null, 2));
} finally {
  if (app) await app.close();
  await rm(directory, { recursive: true, force: true });
}
