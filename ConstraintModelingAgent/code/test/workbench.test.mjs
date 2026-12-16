import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { readHandoff, makeSnapshot, snapshotDigest } from '../src/handoff.mjs';
import { WorkbenchStore } from '../src/store.mjs';
import { Workbench } from '../src/workbench.mjs';

const defaults = [{ id: 'augmentation-mode', status: 'accepted' }];
const actor = '工程测试操作者';
const confirmation = (revision) => ({ revision, actor, acknowledge: true });

function controlledBuild(input) {
  const { confirmedValues, tendencies } = input;
  return {
    engineeringOnly: true, model: { formula: 'synthetic verification' }, modelValid: true, capabilityStatus: 'pending',
    rules: tendencies.map(({ id }) => ({ id: `synthetic-${id}`, tendencyId: id,
      criterion: confirmedValues.requirements.find((item) => item.tendencyId === id)?.criterion ?? '工程占位判据' })),
    diagnostics: [{ severity: 'info', code: 'engineering_only', message: '工程测试产物' }],
  };
}

function openWorkbench(t, { path = ':memory:', modeling = { buildModel: controlledBuild } } = {}) {
  const store = new WorkbenchStore(path);
  t.after(() => store.close());
  return new Workbench({ store, modeling });
}

async function confirmedExample(workbench, config = {}) {
  const task = await workbench.createExample();
  const draft = workbench.save(task.task.id, { revision: task.revision, config: { ...config, defaultDecisions: defaults } });
  return workbench.confirm(task.task.id, confirmation(draft.revision));
}

function preflight(workbench, current, requestKey, restartRunId) {
  return workbench.startRun(current.task.id, { snapshot: current.snapshot, purpose: 'preflight', requestKey, restartRunId });
}

test('confirmation is explicit, defaults bind actual values, and modeling rejects forged, stale or unconfirmed snapshots', async (t) => {
  const workbench = openWorkbench(t);
  const draft = await workbench.createExample();
  const { id } = draft.task;
  const serverDraft = makeSnapshot(draft.task, workbench.store.revision(id, draft.revision));
  await assert.rejects(preflight(workbench, { ...draft, snapshot: serverDraft }, 'draft'), { code: 'unconfirmed_snapshot' });
  assert.throws(() => workbench.confirm(id, confirmation(draft.revision)), { code: 'configuration_incomplete' });

  const attemptedRemoval = workbench.save(id, { revision: draft.revision, config: { defaults: [], defaultValues: { 'augmentation-mode': 'task_defined' } } });
  assert.equal(attemptedRemoval.revision, draft.revision);
  assert.equal(attemptedRemoval.config.defaults[0].status, 'pending');
  const edited = workbench.save(id, { revision: draft.revision, config: {
    candidateLimit: 0, defaultDecisions: [{ id: 'augmentation-mode', status: 'overridden', value: 'task_defined' }],
  } });
  assert.equal(edited.config.augmentationMode, 'task_defined');
  assert.equal(edited.config.candidateLimit, 0);
  assert.throws(() => workbench.confirm(id, { ...confirmation(edited.revision), acknowledge: false }), { code: 'confirmation_required' });

  const confirmed = workbench.confirm(id, confirmation(edited.revision));
  assert.equal(confirmed.confirmation.type, 'fixture_preflight_confirmed');
  assert.equal(confirmed.confirmation.config_digest, confirmed.snapshot.config_digest);
  assert.deepEqual(confirmed.snapshot.confirmation_event_refs, [confirmed.confirmation.id]);
  assert.equal(workbench.confirm(id, confirmation(edited.revision)).confirmation.id, confirmed.confirmation.id);

  const altered = structuredClone(confirmed.snapshot);
  altered.confirmed_values.targetCount = 400;
  await assert.rejects(preflight(workbench, { ...confirmed, snapshot: altered }, 'edited'), { code: 'snapshot_mismatch' });
  altered.config_digest = snapshotDigest(altered);
  await assert.rejects(preflight(workbench, { ...confirmed, snapshot: altered }, 'redigested'), { code: 'snapshot_mismatch' });
  await assert.rejects(preflight(workbench, { ...confirmed, snapshot: { ...confirmed.snapshot, confirmation_event_refs: ['made-up'] } }, 'event'),
    { code: 'snapshot_mismatch' });
  await assert.rejects(workbench.startRun(id, { snapshot: confirmed.snapshot, purpose: 'modeling', requestKey: 'formal' }), { code: 'run_mode_mismatch' });

  const run = await preflight(workbench, confirmed, 'preflight-one');
  assert.equal(run.status, 'completed');
  assert.equal(run.generation_ready, false);
  assert.equal(workbench.task(id, draft.revision).confirmation, null);
  assert.throws(() => workbench.handoff(id, run.id, 'dispatch'), { code: 'generation_not_ready' });
  const bundle = workbench.handoff(id, run.id, 'preflight');
  const t3 = readHandoff(JSON.stringify(bundle), { consumer: 'T3', purpose: 'preflight' });
  const t4 = readHandoff(Buffer.from(JSON.stringify(bundle)), { consumer: 'T4', purpose: 'preflight', expectedBinding: t3.binding });
  assert.deepEqual(t3.binding, t4.binding);
  assert.equal(t3.engineeringOnly, true);
  assert.equal(t4.rules.length, 1);
  assert.throws(() => readHandoff(bundle, { consumer: 'T3', purpose: 'dispatch' }), { code: 'handoff_purpose_mismatch' });
  const corrupted = structuredClone(bundle);
  corrupted.artifacts.rules[0].criterion = 'modified';
  assert.throws(() => readHandoff(corrupted, { consumer: 'T4' }), { code: 'invalid_handoff' });
  assert.throws(() => readHandoff(bundle, { consumer: 'T4', expectedBinding: { config_revision: edited.revision + 1 } }), { code: 'handoff_binding_mismatch' });

  const next = workbench.save(id, { revision: confirmed.revision, config: { targetCount: 0 } });
  assert.equal(next.confirmation, null);
  assert.equal(next.config.targetCount, 0);
  assert.throws(() => workbench.save(id, { revision: confirmed.revision, config: { targetCount: 2 } }), { code: 'stale_revision' });
  await assert.rejects(preflight(workbench, confirmed, 'expired'), { code: 'stale_revision' });
  assert.deepEqual(workbench.handoff(id, run.id, 'preflight'), bundle);
  assert.equal((await preflight(workbench, confirmed, 'preflight-one')).id, run.id);
});

test('concurrent editing cannot alter a running snapshot and only explicit stop and restart change the run', async (t) => {
  const directory = await mkdtemp(join(tmpdir(), 't2-workbench-engineering-'));
  t.after(() => rm(directory, { recursive: true, force: true }));
  const database = join(directory, 'workbench.sqlite');
  const entered = Promise.withResolvers();
  const unfreeze = Promise.withResolvers();
  let firstInput;
  const modeling = { async buildModel(input, options) {
    assert.equal(options.confirmationEvent.config_digest, input.config_digest);
    if (!firstInput) {
      firstInput = { input, options };
      entered.resolve();
      await unfreeze.promise;
    }
    return controlledBuild(input);
  } };
  const workbench = openWorkbench(t, { path: database, modeling });
  const otherProcess = openWorkbench(t, { path: database, modeling });
  const v1 = await confirmedExample(workbench);
  const pending = preflight(workbench, v1, 'pending');
  await entered.promise;
  const replay = await preflight(otherProcess, v1, 'pending');
  assert.equal(replay.status, 'running');
  assert.equal(workbench.task(v1.task.id).runs.length, 1);
  await assert.rejects(preflight(otherProcess, v1, 'second-request'), { code: 'run_in_progress' });

  const changed = otherProcess.save(v1.task.id, { revision: v1.revision, config: { targetCount: 7 } });
  const v2 = otherProcess.confirm(v1.task.id, confirmation(changed.revision));
  assert.equal(firstInput.input.confirmedValues.targetCount, 5);
  assert.equal(workbench.run(v1.task.id, replay.id).snapshot.config_digest, v1.snapshot.config_digest);
  await assert.rejects(preflight(workbench, v2, 'cannot-restart', replay.id), { code: 'restart_requires_stop' });
  await assert.rejects(preflight(workbench, v2, 'pending'), { code: 'request_key_conflict' });

  assert.equal(workbench.stopRun(v1.task.id, replay.id).status, 'stopped');
  assert.equal(firstInput.options.signal.aborted, true);
  const restarted = await preflight(otherProcess, v2, 'restart', replay.id);
  assert.equal(restarted.restart_run_id, replay.id);
  assert.equal(restarted.snapshot.confirmed_values.targetCount, 7);
  unfreeze.resolve();
  assert.equal((await pending).status, 'stopped');
  assert.equal(workbench.run(v1.task.id, replay.id).result, null);
  assert.throws(() => workbench.handoff(v1.task.id, replay.id), { code: 'run_not_completed' });

  const reopened = new WorkbenchStore(database);
  t.after(() => reopened.close());
  const review = new Workbench({ store: reopened, modeling });
  assert.equal(review.task(v1.task.id, v1.revision).confirmation.id, v1.confirmation.id);
  assert.equal(review.handoff(v1.task.id, restarted.id).binding.config_digest, v2.snapshot.config_digest);
});

test('a T4 rule omission preserves original generation and supports a rechecked revision', async (t) => {
  const workbench = openWorkbench(t);
  const initial = await workbench.createExample();
  const taskId = initial.task.id;
  const tendency = initial.tendencies[0];
  const requirement = { id: 'shape', label: '同病灶形态和边界', kind: 'preserve_finding', tendencyId: tendency.id };
  const draft = workbench.save(taskId, { revision: initial.revision, config: {
    requirements: [{ ...requirement, criterion: '工程演示只记录椭圆形' }], defaultDecisions: defaults,
  } });
  const v1 = workbench.confirm(taskId, confirmation(draft.revision));
  const original = await preflight(workbench, v1, 'original');
  const submission = {
    revision: v1.revision, candidateRef: 'fixture://candidate/001', reportRef: 'fixture://report/001',
    generationRunId: original.id, reviewedRunId: original.id, tendencyId: tendency.id,
    originalText: tendency.originalText, rulesVersion: original.binding.rules_version,
    ruleId: original.result.rules[0].id, difference: '工程演示发现规则遗漏同一病灶的边界清楚。',
  };
  assert.throws(() => workbench.reportFeedback(taskId, { ...submission, originalText: '截断后的原文' }), { code: 'feedback_binding_mismatch' });
  assert.throws(() => workbench.reportFeedback(taskId, { ...submission, rulesVersion: 'unknown' }), { code: 'feedback_binding_mismatch' });
  const report = workbench.reportFeedback(taskId, submission);
  assert.equal(report.intake_status, 'hold_requested');
  assert.equal(report.draft_revision, v1.revision + 1);
  assert.equal(workbench.reportFeedback(taskId, submission).id, report.id);
  assert.equal(workbench.task(taskId).confirmation, null);
  assert.throws(() => workbench.bindRecheck(taskId, report.id, { runId: original.id }), { code: 'stale_revision' });

  const draftWithNote = workbench.save(taskId, { revision: report.draft_revision, config: {
    feedbackResolutions: [{ feedbackId: report.id, text: '合成复核从同一掩膜判读形态与边界。' }],
  } });
  const noteVersion = workbench.confirm(taskId, confirmation(draftWithNote.revision));
  const noRuleChange = await preflight(workbench, noteVersion, 'same-rule');
  assert.throws(() => workbench.bindRecheck(taskId, report.id, { runId: noRuleChange.id }), { code: 'unchanged_rules' });

  const revised = workbench.save(taskId, { revision: noteVersion.revision, config: {
    requirements: [{ ...requirement, criterion: '工程演示记录同一病灶呈椭圆形且边界清楚' }],
  } });
  const v2 = workbench.confirm(taskId, confirmation(revised.revision));
  const result = await preflight(workbench, v2, 'corrected');
  const rebound = workbench.bindRecheck(taskId, report.id, { runId: result.id });
  assert.equal(rebound.status, 'awaiting_t4_review');
  assert.equal(rebound.generation_binding.run_id, original.id);
  assert.equal(rebound.previous_review_binding.rules_version, original.binding.rules_version);
  assert.equal(rebound.recheck_binding.rules_version, result.binding.rules_version);
  assert.equal(rebound.original_text, tendency.originalText);
  assert.deepEqual(original.result.model, result.result.model);
  assert.notEqual(original.binding.model_version, result.binding.model_version);
  assert.notEqual(original.binding.rules_version, result.binding.rules_version);
  assert.deepEqual(rebound.previous_rules, original.result.rules);
  assert.deepEqual(rebound.new_rules, result.result.rules);
  assert.equal(workbench.bindRecheck(taskId, report.id, { runId: result.id }).id, rebound.id);
  const reviewSource = { reportRef: 'fixture://review/001', notes: '工程规则文字对照已完成。', outcome: 'rules_aligned' };
  const reported = workbench.reportRecheck(taskId, report.id, rebound.id, reviewSource);
  assert.equal(reported.binding.run_id, result.id);
  assert.equal(reported.mode, 'fixture');
  assert.equal(workbench.reportRecheck(taskId, report.id, rebound.id, reviewSource).id, reported.id);
  assert.equal(workbench.task(taskId).feedback[0].rechecks[0].reports.length, 1);
  assert.deepEqual(workbench.handoff(taskId, original.id).artifacts.rules, original.result.rules);
});
