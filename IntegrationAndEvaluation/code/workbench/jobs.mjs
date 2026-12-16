import { spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { closeSync, openSync, readFileSync } from 'node:fs';
import { mkdir, open, realpath, stat } from 'node:fs/promises';
import { isAbsolute, join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { fileURLToPath } from 'node:url';
import { isDeepStrictEqual } from 'node:util';
import { isObject, WorkbenchError } from '../../../ConstraintModelingAgent/code/src/workbench-config.mjs';
import {
  createPublicationReader, readBatchProgress, readRunReport, sendVerifiedZip, verifiedPublication,
} from './job-evidence.mjs';
import { jobStatus, jobView } from './job-view.mjs';

const runner = fileURLToPath(new URL('../run_task.py', import.meta.url));
const routePattern = /^\/api\/workflow\/tasks\/(?<taskId>[A-Za-z0-9_-]{1,96})\/runs\/(?<runId>[A-Za-z0-9_-]{1,96})\/job(?:\/(?<asset>download|report)|\/samples\/(?<sampleId>[a-f0-9]{64})\/(?<role>original|candidate))?$/u;
const materialIdPattern = /^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$/u;
const runIdPattern = /^[A-Za-z0-9_-]{1,96}$/u;
const defaults = {
  method: 'mscea', seed: 11, budget: 60, population: 10, firstCount: 1,
  controls: null, marginPx: null, maxDisplacementPx: null,
};
const integers = {
  seed: ['seed', 0, Number.MAX_SAFE_INTEGER],
  budget: ['budget', 1, 100_000],
  population: ['population', 1, 1_000],
  firstCount: ['first-count', 1, Number.MAX_SAFE_INTEGER],
  controls: ['controls', 3, 4_096],
  marginPx: ['margin-px', 1, 4_096],
  maxDisplacementPx: ['max-displacement-px', 1, 4_096],
};

function json(response, status, value) {
  response.writeHead(status, { 'content-type': 'application/json; charset=utf-8' });
  response.end(JSON.stringify(value));
}

function unavailable() {
  return new WorkbenchError(404, 'workflow_job_not_found', '当前建模运行尚未提交 T3 至 T5 作业。');
}

function conflict(message, details) {
  return new WorkbenchError(409, 'workflow_job_conflict', message, details);
}

async function readIntent(request) {
  if (request.headers['content-type']?.split(';')[0].trim().toLowerCase() !== 'application/json') {
    throw new WorkbenchError(415, 'json_required', '请以 application/json 提交。');
  }
  const limit = 8192;
  if (Number(request.headers['content-length']) > limit) {
    throw new WorkbenchError(413, 'body_too_large', '作业设置超过允许大小。');
  }
  const chunks = [];
  let size = 0;
  for await (const chunk of request) {
    size += chunk.length;
    if (size > limit) throw new WorkbenchError(413, 'body_too_large', '作业设置超过允许大小。');
    chunks.push(chunk);
  }
  let input;
  try {
    input = JSON.parse(Buffer.concat(chunks));
  } catch {
    throw new WorkbenchError(400, 'invalid_json', '作业请求的 JSON 格式有误。');
  }
  if (!isObject(input)) throw new WorkbenchError(422, 'json_object_required', '作业请求必须为对象。');
  const { materialId, reviewRunId = null, ...settings } = input;
  if ((materialId !== undefined && (typeof materialId !== 'string' || !materialIdPattern.test(materialId)))
    || (reviewRunId !== null && (typeof reviewRunId !== 'string' || !runIdPattern.test(reviewRunId)))) {
    throw new WorkbenchError(422, 'workflow_invalid_id', '请选择工作台登记的材料和建模运行编号。');
  }
  for (const [key, value] of Object.entries(settings)) {
    if (key === 'method' && ['mhoa', 'mscea', 'hybrid'].includes(value)) continue;
    const field = Object.hasOwn(integers, key) ? integers[key] : null;
    if (field && ((value === null && defaults[key] === null)
      || (Number.isSafeInteger(value) && field[1] <= value && value <= field[2]))) continue;
    throw new WorkbenchError(422, 'workflow_invalid_setting', `T3 运行设置无效：${key}。`, {
      field: key, ...(field ? { minimum: field[1], maximum: field[2] } : {}),
    });
  }
  return { materialId, reviewRunId, settings };
}

function matches(intent, job) {
  return (intent.materialId === undefined || intent.materialId === job.materialId)
    && Object.entries(intent.settings).every(([key, value]) => value === job.settings[key]);
}

function validateConfirmedRun(task, run) {
  if (task.revision !== run.config_revision || !task.confirmation || !task.snapshot
    || !isDeepStrictEqual(task.snapshot, run.snapshot)) {
    throw new WorkbenchError(409, 'workflow_confirmation_required', '请使用当前已确认修订的建模运行。', {
      revision: task.revision,
    });
  }
  if (run.status !== 'completed' || !run.binding || run.result?.modelValid !== true) {
    throw new WorkbenchError(422, 'workflow_model_required', '请先完成可用的 T2 建模。', {
      status: run.status, diagnostic: run.diagnostic,
    });
  }
}

function spawnArgs(job, directory) {
  const { settings } = job;
  const args = ['-B', runner, '--t2-url', job.origin, '--task-id', job.taskId, '--run-id', job.runId,
    '--materials', job.manifestPath, '--out', directory, '--method', settings.method];
  for (const [key, [flag]] of Object.entries(integers)) {
    if (settings[key] !== null) args.push(`--${flag}`, String(settings[key]));
  }
  if (job.reviewRunId) args.push('--review-run-id', job.reviewRunId);
  return args;
}

function logFile(directory, job) {
  return join(directory, `worker-${job.attemptId}.log`);
}

async function diagnostic(directory, job) {
  if (job.exit?.error) return job.exit.error;
  try {
    const handle = await open(logFile(directory, job), 'r');
    try {
      const { size } = await handle.stat();
      const bytes = Buffer.alloc(Math.min(size, 3072));
      await handle.read(bytes, 0, bytes.length, Math.max(size - bytes.length, 0));
      return bytes.toString().trim();
    } finally {
      await handle.close();
    }
  } catch (error) {
    if (error.code === 'ENOENT') return null;
    throw error;
  }
}

function existingWorker(job, directory) {
  if (!job.pid || job.exit) return false;
  try {
    if (process.platform === 'linux') {
      const args = readFileSync(`/proc/${job.pid}/cmdline`, 'utf8').split('\0');
      return args[2] === runner && args[args.indexOf('--out') + 1] === directory;
    }
    process.kill(job.pid, 0);
    return true;
  } catch (error) {
    if (['ENOENT', 'ESRCH'].includes(error.code)) return false;
    throw error;
  }
}

function stopWorker(child, signal) {
  if (!child.pid || child.exitCode !== null || child.signalCode !== null) return;
  try {
    if (process.platform === 'win32') child.kill(signal);
    else process.kill(-child.pid, signal);
  } catch (error) {
    if (error.code !== 'ESRCH') throw error;
  }
}

export class WorkflowJobs {
  constructor({ dataDir, python, resolveMaterial }) {
    this.dataDir = dataDir;
    this.python = python;
    this.resolveMaterial = resolveMaterial;
    this.publications = createPublicationReader(python);
    this.starting = new Map();
    this.workers = new Map();
    this.closed = false;
    this.db = new DatabaseSync(join(dataDir, 'workflow-jobs.sqlite'));
    this.db.exec(`
      PRAGMA busy_timeout = 5000;
      PRAGMA journal_mode = WAL;
      CREATE TABLE IF NOT EXISTS jobs (
        task_id TEXT NOT NULL, run_id TEXT NOT NULL, attempt_id TEXT NOT NULL, document TEXT NOT NULL,
        PRIMARY KEY (task_id, run_id)
      ) STRICT;
    `);
  }

  record(taskId, runId) {
    const row = this.db.prepare('SELECT document FROM jobs WHERE task_id = ? AND run_id = ?').get(taskId, runId);
    return row ? JSON.parse(row.document) : null;
  }

  save(job, previous) {
    const document = JSON.stringify(job);
    const updated = previous
      ? this.db.prepare('UPDATE jobs SET attempt_id = ?, document = ? WHERE task_id = ? AND run_id = ? AND attempt_id = ?')
        .run(job.attemptId, document, job.taskId, job.runId, previous.attemptId)
      : this.db.prepare('INSERT OR IGNORE INTO jobs VALUES (?, ?, ?, ?)').run(job.taskId, job.runId, job.attemptId, document);
    return Number(updated.changes) === 1;
  }

  directory(taskId, runId) {
    return join(this.dataDir, 'jobs', taskId, runId);
  }

  async inspect(job, base, { index = true } = {}) {
    const directory = this.directory(job.taskId, job.runId);
    const active = this.workers.has(job.attemptId) || existingWorker(job, directory);
    const [latest, batch] = await Promise.all([readRunReport(directory, job), readBatchProgress(directory, job)]);
    const report = !active && latest?.sha256 !== job.previousReportSha ? latest : null;
    const state = jobStatus(job, active, report, !active && !report ? await diagnostic(directory, job) : null);
    const result = report?.value;
    const expectedPublication = Boolean(result?.evidence_zip || result?.qualified_pairs > 0 || result?.status === 'delivered');
    let publication = expectedPublication ? await verifiedPublication(directory, job, report.value, batch.pin) : null;
    let samples = null;
    if (publication && index) {
      const verified = await this.publications.samples(publication);
      if (verified.valid) samples = verified.rows;
      else publication = null;
    }
    const evidenceInvalid = Boolean(expectedPublication && !publication);
    const verifiedReport = evidenceInvalid ? null : report;
    return { state, batch, active, latest, report: verifiedReport, publication, samples: samples ?? [],
      view: jobView({ job, active, report: verifiedReport, state, batch, publication, samples, base, evidenceInvalid }) };
  }

  launch(job, directory) {
    let descriptor;
    try {
      descriptor = openSync(logFile(directory, job), 'wx', 0o600);
      const args = spawnArgs(job, directory);
      const child = spawn(this.python, args, {
        detached: process.platform !== 'win32',
        env: { ...process.env, OPENBLAS_NUM_THREADS: '1', OMP_NUM_THREADS: '1', PYTHONDONTWRITEBYTECODE: '1' },
        stdio: ['ignore', descriptor, descriptor],
      });
      let errorMessage;
      child.once('error', (error) => { errorMessage = `T5 子进程无法启动（${error.code ?? error.message}）。`; });
      const done = new Promise((resolve) => {
        child.once('close', (code, signal) => {
          this.workers.delete(job.attemptId);
          try {
            this.save({ ...job, pid: child.pid ?? null, exit: { code, signal, error: errorMessage } }, job);
          } catch (error) {
            console.error(error);
          } finally {
            resolve();
          }
        });
      });
      this.workers.set(job.attemptId, { child, done });
      this.save({ ...job, pid: child.pid ?? null }, job);
    } catch (error) {
      this.save({ ...job, exit: { code: null, signal: null, error: `无法启动 T5 子进程（${error.code ?? error.message}）。` } }, job);
    } finally {
      if (descriptor !== undefined) closeSync(descriptor);
    }
  }

  start(intent, taskId, runId, base, context) {
    const pending = this.starting.get(base);
    if (pending) {
      return pending.promise.then((view) => {
        if (!matches(intent, view) || intent.reviewRunId !== view.reviewRunId) {
          throw conflict('此运行正在提交其他作业设置，请刷新查看当前作业。', { runId });
        }
        return view;
      });
    }
    const promise = this.prepare(intent, taskId, runId, base, context).finally(() => this.starting.delete(base));
    this.starting.set(base, { promise });
    return promise;
  }

  async prepare(intent, taskId, runId, base, { workbench, t2Origin }) {
    const saved = this.record(taskId, runId);
    const run = workbench.run(taskId, runId);
    const task = workbench.task(taskId);
    const directory = this.directory(taskId, runId);
    const current = saved && await this.inspect(saved, base);
    const sameInputs = saved && matches(intent, saved);
    const reviewRunId = intent.reviewRunId;
    const sameAttempt = sameInputs && reviewRunId === saved.reviewRunId;
    if (current?.active) {
      if (!sameAttempt) throw conflict('作业正在运行，请先读取当前作业状态。', { runId });
      return current.view;
    }
    const registration = workbench.t5Batch(taskId, runId);
    if (registration && (!saved || registration.binding.run_id !== runId || registration.output_ref !== directory)) {
      throw new WorkbenchError(409, 't5_batch_already_bound', '该确认修订已有 T5 批次，请使用原运行与工作目录。', {
        batchId: registration.batch_id, runId: registration.binding.run_id,
      });
    }
    if ((current?.batch.pin || registration) && !sameInputs) {
      throw conflict('本批已绑定材料和设置，可按已登记输入恢复。', { runId });
    }
    if (current && sameAttempt && !current.view.canRetry) return current.view;
    if (current && sameAttempt && ['capability_incomplete', 'engineering_only'].includes(current.state.status)) return current.view;
    if (current && !reviewRunId && !current.view.canRetry) return current.view;
    if (current && !reviewRunId && current.state.reason?.code === 'rule_review_required') return current.view;
    if (saved && saved.origin !== t2Origin) {
      throw conflict('请以此作业原使用的统一工作台端口恢复批次。', { origin: saved.origin, runId });
    }
    if (reviewRunId) {
      if (!current?.batch.pin || !registration || current.batch.result?.status !== 'rule_gap') {
        throw conflict('此运行没有可按新版规则复核的正式候选。', { runId });
      }
      const review = workbench.run(taskId, reviewRunId);
      validateConfirmedRun(task, review);
      if (review.config_revision <= run.config_revision || review.binding.rules_version === run.binding.rules_version) {
        throw conflict('请为已调整的规则确认一个更新修订并完成 T2 建模。', { runId });
      }
    } else {
      validateConfirmedRun(task, run);
    }
    const materialId = intent.materialId ?? saved?.materialId;
    if (!materialId) throw new WorkbenchError(422, 'workflow_material_required', '请先选择已登记的影像与标注。');
    const reused = saved && materialId === saved.materialId;
    const material = reused ? { manifestPath: saved.manifestPath } : await this.resolveMaterial(materialId, { task, run });
    if (!material) throw new WorkbenchError(404, 'workflow_material_not_found', '找不到登记的影像素材。');
    const manifest = typeof material === 'string' ? material : material.manifestPath;
    if (typeof manifest !== 'string' || !isAbsolute(manifest)) {
      throw new WorkbenchError(422, 'workflow_invalid_material', '已登记素材缺少可用的本机材料清单。');
    }
    const manifestPath = await realpath(manifest).catch((error) => {
      if (error.code === 'ENOENT') throw new WorkbenchError(422, 'workflow_invalid_material', '已登记的材料清单在本机缺失。');
      throw error;
    });
    if (!(await stat(manifestPath)).isFile()) {
      throw new WorkbenchError(422, 'workflow_invalid_material', '已登记的材料清单必须是普通文件。');
    }
    const settings = {
      ...defaults,
      ...(reused ? saved.settings : Object.fromEntries(Object.entries(material.defaults ?? {}).filter(([key]) => Object.hasOwn(defaults, key)))),
      ...intent.settings,
    };
    const { targetCount: target, candidateLimit: limit } = run.snapshot.confirmed_values;
    if (settings.firstCount > limit) {
      throw new WorkbenchError(422, 'first_count_exceeds_limit', '首轮申请数不能超过该修订的累计候选上限。', { limit });
    }
    await mkdir(directory, { mode: 0o700, recursive: true });
    if (await realpath(directory) !== directory) throw conflict('作业目录必须位于统一工作台的数据目录中。');
    if (this.closed) throw new WorkbenchError(503, 'workflow_stopping', '统一工作台正在停止。');
    const job = {
      taskId, runId, materialId, manifestPath, settings, reviewRunId, target, limit, origin: t2Origin,
      batchId: `t5-${runId}`, binding: run.binding, attemptId: randomUUID(),
      previousReportSha: current?.latest?.sha256 ?? null, pid: null, exit: null,
    };
    if (!this.save(job, saved)) {
      const changed = this.record(taskId, runId);
      if (!changed || !matches(intent, changed) || reviewRunId !== changed.reviewRunId) {
        throw conflict('另一个请求已提交作业，请刷新查看当前状态。', { runId });
      }
      return (await this.inspect(changed, base)).view;
    }
    this.launch(job, directory);
    return (await this.inspect(this.record(taskId, runId), base)).view;
  }

  async handle(request, response, url, context) {
    const match = routePattern.exec(url.pathname);
    if (!match) return false;
    const { taskId, runId, asset, sampleId, role } = match.groups;
    const base = `/api/workflow/tasks/${taskId}/runs/${runId}/job`;
    if (!asset && !sampleId && request.method === 'POST') {
      const view = await this.start(await readIntent(request), taskId, runId, base, context);
      json(response, view.active ? 202 : 200, view);
      return true;
    }
    if (!['GET', 'HEAD'].includes(request.method)) return false;
    const job = this.record(taskId, runId);
    if (!job) throw unavailable();
    if (!isDeepStrictEqual(context.workbench.run(taskId, runId).binding, job.binding)) throw unavailable();
    const info = await this.inspect(job, base, { index: asset !== 'download' });
    if (asset === 'report' && info.report) {
      response.writeHead(200, {
        'content-type': 'application/json; charset=utf-8', 'content-length': info.report.bytes.length,
        'content-disposition': `attachment; filename="corpusforge-${runId}-report.json"`,
      });
      response.end(request.method === 'HEAD' ? undefined : info.report.bytes);
    } else if (asset === 'download' && info.publication) {
      await sendVerifiedZip(request, response, info.publication, runId);
    } else if (sampleId && info.publication && info.samples.some((sample) => sample.id === sampleId && sample.images.includes(role))) {
      const pixels = await this.publications.image(info.publication, sampleId, role);
      response.writeHead(200, { 'content-type': 'image/png', 'content-length': pixels.length });
      response.end(request.method === 'HEAD' ? undefined : pixels);
    } else if (!asset && !sampleId) {
      json(response, 200, info.view);
    } else {
      throw new WorkbenchError(404, 'workflow_artifact_not_found', '此任务和运行没有可供读回的该项证据。');
    }
    return true;
  }

  async close(httpClosed) {
    this.closed = true;
    const workers = [...this.workers.values()];
    for (const { child } of workers) stopWorker(child, 'SIGTERM');
    const timer = setTimeout(() => {
      for (const { child } of workers) stopWorker(child, 'SIGKILL');
    }, 3000);
    timer.unref();
    try {
      await Promise.allSettled([httpClosed, ...workers.map(({ done }) => done),
        ...[...this.starting.values()].map(({ promise }) => promise)]);
    } finally {
      clearTimeout(timer);
      this.db.close();
    }
  }
}
