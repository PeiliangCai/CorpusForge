const messages = {
  target_reached: '本批已达到确认的交付目标。',
  candidate_limit_reached: '本批已用完确认的候选额度。',
  search_exhausted_without_new_candidate: '补生成没有新增候选，本次搜索已结束。',
  material_unavailable: '登记的材料未覆盖当前倾向或生成范围。',
  distribution_unmet: '已有通过筛选的图文对，确认的分布要求尚未达成。',
  independent_review_required: '候选涉及未标注的邻近结构，需要独立观察后复核。',
  engineering_only: '工程样例已记录能力试算结果。',
  generation_not_ready: '当前素材和设置未覆盖已确认的 T3 生成范围。',
  rule_review_required: 'T4 发现规则差异，已送回当前任务等待修订确认。',
  unsupported_reading_output: '已确认的配文格式暂不受 T4 支持。',
  batch_already_bound: '此确认修订已有正式批次，请打开原建模运行。',
};

const retryable = new Set([
  'interrupted', 'failed', 'capability_incomplete', 'engineering_only',
  'batch_evidence_missing', 'dispatch_changed', 'dispatch_revoked', 'dispatch_inputs_mismatch',
  'batch_inputs_changed', 'waiting_confirmation',
]);

const failed = new Set(['failed', 'interrupted', 'batch_evidence_missing']);

function phase(status, message) {
  return { status, message };
}

function phases({ active, status, job, batch, reason, publication, evidenceInvalid }) {
  const last = batch.rounds.at(-1);
  const waiting = {
    t3: phase('waiting', '等待执行 T3 能力试算。'),
    t4: phase('waiting', '等待 T3 产生候选。'),
    t5: phase('waiting', '等待 T4 筛选与配文。'),
  };
  const generated = phase('completed', 'T3 已记录正式生成的候选。');
  const screened = phase('completed', 'T4 已记录筛选和入选结果。');
  if (active) {
    if (job.reviewRunId) return {
      t3: generated,
      t4: phase('running', 'T4 正在用新版规则复核原候选。'),
      t5: phase('running', 'T5 正在核对同任务的复核回执。'),
    };
    if (!last) return { ...waiting, t3: phase('running', batch.pin ? 'T3 正在执行正式派发。' : 'T3 正在核验能力。') };
    if (last.status === 'generated') {
      return { ...waiting, t3: generated, t4: phase('running', 'T4 正在执行候选筛选。') };
    }
    if (last.status === 'screened') {
      return { t3: generated, t4: phase('running', 'T4 正在登记筛选结果。'),
        t5: phase('running', 'T5 正在核对本轮产物与额度。') };
    }
    return {
      t3: batch.status?.stop_reason ? generated : phase('running', 'T3 在同一批额度内处理补生成。'),
      t4: screened,
      t5: phase('running', 'T5 正在核对回执或读回交付包。'),
    };
  }
  if (!last) return {
    ...waiting,
    t3: phase(status === 'engineering_only' ? 'completed' : failed.has(status) ? 'failed' : 'blocked',
      reason?.message ?? 'T3 没有产生正式候选。'),
  };
  if (status === 'rule_recheck_completed') return {
    t3: generated,
    t4: reason ? phase('blocked', reason.message) : phase('completed', 'T4 已用新版规则复核原候选。'),
    t5: evidenceInvalid ? phase('failed', '交付证据与核验摘要不一致。')
      : phase('completed', 'T5 已核对同任务的复核回执。'),
  };
  const pending = ['pending_review', 'waiting_confirmation', 'unsupported_reading_output', 'rule_gap'].includes(status);
  return {
    t3: generated,
    t4: pending ? phase('blocked', reason?.message ?? '候选需要进一步复核。')
      : last.status === 'generated' ? phase('failed', '本轮尚无可读回的 T4 筛选记录。') : screened,
    t5: evidenceInvalid ? phase('failed', '交付证据与核验摘要不一致。')
      : failed.has(status) ? phase('failed', reason?.message ?? 'T5 运行中断。')
      : pending ? phase('blocked', 'T5 已保留本批证据，等待复核。')
      : publication ? phase('completed', 'T5 已读回并核对本任务的归档。')
      : phase('blocked', reason?.message ?? 'T5 没有可读回的交付包。'),
  };
}

export function jobStatus(job, active, report, failure) {
  if (active) return { status: 'running', reason: null };
  if (!report) return job.exit && (job.exit.error || job.exit.code !== null)
    ? { status: 'failed', reason: { code: 'workflow_worker_failed', message: failure || 'T5 子进程退出，未写入本次运行报告。' } }
    : { status: 'interrupted', reason: { code: 'workflow_worker_interrupted', message: '本次运行中断，可在原目录重试。' } };
  const value = report.value;
  if (value.status === 'rule_recheck_completed') {
    const pending = value.rechecks?.some((entry) => entry.receipt?.outcome === 'needs_review');
    return { status: value.status, reason: pending ? {
      code: 'independent_review_required', message: '新版规则复核已登记，仍有候选需要独立观察。',
    } : null };
  }
  const code = value.reason?.code ?? value.stop_reason;
  const reason = code ? { ...value.reason, code, message: messages[code] ?? value.reason?.message ?? code } : null;
  return { status: value.status, reason };
}

export function jobView({ job, active, report, state, batch, publication, evidenceInvalid, samples, base }) {
  const { status, reason } = evidenceInvalid
    ? { status: 'failed', reason: { code: 'workflow_evidence_changed', message: '本批交付证据未通过读回，请检查本机文件。' } }
    : state;
  const result = report?.value;
  const counts = result?.counts ?? batch.status;
  const generated = counts?.generated_candidate_count ?? 0;
  const selected = counts?.selected_count ?? 0;
  return {
    taskId: job.taskId,
    runId: job.runId,
    materialId: job.materialId,
    reviewRunId: job.reviewRunId ?? null,
    revision: job.binding.config_revision,
    attemptId: job.attemptId,
    status,
    active,
    canRetry: !active && retryable.has(status),
    inputsLocked: Boolean(batch.pin),
    settings: job.settings,
    reason,
    phases: phases({ active, status, job, batch, reason, publication, evidenceInvalid }),
    counts: {
      target: counts?.target_count ?? job.target,
      limit: counts?.candidate_limit ?? job.limit,
      generated,
      selected,
      missing: counts?.missing_count ?? job.target - selected,
      remaining: counts?.remaining_candidate_limit ?? job.limit - generated,
    },
    rounds: batch.rounds,
    previewUnavailable: Boolean(publication && samples === null),
    samples: (samples ?? []).map(({ images, ...sample }) => ({
      ...sample,
      originalUrl: images.includes('original') ? `${base}/samples/${sample.id}/original` : null,
      candidateUrl: images.includes('candidate') ? `${base}/samples/${sample.id}/candidate` : null,
    })),
    downloads: {
      zip: publication?.qualified ? `${base}/download` : null,
      evidence: publication && !publication.qualified ? `${base}/download` : null,
      report: report ? `${base}/report` : null,
    },
    feedback: result?.rule_feedback ?? batch.result?.feedback ?? [],
    rechecks: result?.rechecks ?? [],
    capability: result?.capability ?? result?.current_capability ?? null,
    metrics: result?.metrics ?? null,
    distribution: result?.distribution ?? [],
  };
}
