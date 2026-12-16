import { mkdirSync } from 'node:fs';
import { dirname } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { WorkbenchError } from './workbench-config.mjs';

const SCHEMA = `
  CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY, config_id TEXT NOT NULL UNIQUE, task_type TEXT NOT NULL,
    mode TEXT NOT NULL CHECK(mode IN ('real', 'fixture')), revision INTEGER NOT NULL,
    created_at TEXT NOT NULL
  ) STRICT;
  CREATE TABLE IF NOT EXISTS revisions (
    task_id TEXT NOT NULL REFERENCES tasks(id), revision INTEGER NOT NULL,
    parent_revision INTEGER, content TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY(task_id, revision)
  ) STRICT;
  CREATE TABLE IF NOT EXISTS confirmations (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL, revision INTEGER NOT NULL,
    event TEXT NOT NULL, UNIQUE(task_id, revision),
    FOREIGN KEY(task_id, revision) REFERENCES revisions(task_id, revision)
  ) STRICT;
  CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL, config_revision INTEGER NOT NULL,
    purpose TEXT NOT NULL CHECK(purpose IN ('modeling', 'preflight')),
    request_key TEXT NOT NULL, request_digest TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('running', 'completed', 'failed', 'stopped')),
    snapshot TEXT NOT NULL, result TEXT, diagnostic TEXT, restart_run_id TEXT REFERENCES runs(id),
    started_at TEXT NOT NULL, finished_at TEXT,
    UNIQUE(task_id, request_key),
    FOREIGN KEY(task_id, config_revision) REFERENCES revisions(task_id, revision)
  ) STRICT;
  CREATE UNIQUE INDEX IF NOT EXISTS one_running_task ON runs(task_id) WHERE status = 'running';
  CREATE TABLE IF NOT EXISTS capability_reports (
    sequence INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), sha256 TEXT NOT NULL,
    content_digest TEXT NOT NULL, controls_dispatch INTEGER NOT NULL CHECK(controls_dispatch IN (0, 1)),
    summary TEXT NOT NULL, report_bytes BLOB NOT NULL, source_bytes BLOB NOT NULL,
    UNIQUE(run_id, sha256)
  ) STRICT;
  CREATE INDEX IF NOT EXISTS capability_reports_by_run ON capability_reports(run_id, sequence DESC);
  CREATE UNIQUE INDEX IF NOT EXISTS capability_report_content
    ON capability_reports(run_id, content_digest) WHERE controls_dispatch = 1;
  CREATE TABLE IF NOT EXISTS capability_dispatches (
    bundle_digest TEXT PRIMARY KEY, run_id TEXT NOT NULL, report_sha256 TEXT NOT NULL, dispatched_at TEXT NOT NULL,
    FOREIGN KEY(run_id, report_sha256) REFERENCES capability_reports(run_id, sha256)
  ) STRICT;
  CREATE INDEX IF NOT EXISTS capability_dispatches_by_run ON capability_dispatches(run_id);
  CREATE TABLE IF NOT EXISTS t5_batches (
    run_id TEXT PRIMARY KEY REFERENCES runs(id), record TEXT NOT NULL
  ) STRICT;
  CREATE TABLE IF NOT EXISTS feedback (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL, draft_revision INTEGER NOT NULL,
    record TEXT NOT NULL,
    FOREIGN KEY(task_id, draft_revision) REFERENCES revisions(task_id, revision)
  ) STRICT;
  CREATE TABLE IF NOT EXISTS rechecks (
    id TEXT PRIMARY KEY, feedback_id TEXT NOT NULL REFERENCES feedback(id),
    run_id TEXT NOT NULL REFERENCES runs(id), record TEXT NOT NULL,
    UNIQUE(feedback_id, run_id)
  ) STRICT;
  CREATE TABLE IF NOT EXISTS recheck_reports (
    id TEXT PRIMARY KEY, recheck_id TEXT NOT NULL REFERENCES rechecks(id),
    report_ref TEXT NOT NULL, record TEXT NOT NULL, UNIQUE(recheck_id, report_ref)
  ) STRICT;
`;

function runRow(row) {
  if (!row) return null;
  return {
    ...row, snapshot: JSON.parse(row.snapshot), result: JSON.parse(row.result), diagnostic: JSON.parse(row.diagnostic),
  };
}

function capabilityReportRow(row) {
  return row ? {
    summary: JSON.parse(row.summary), reportBytes: Buffer.from(row.report_bytes), sourceBytes: Buffer.from(row.source_bytes),
  } : null;
}

export class WorkbenchStore {
  constructor(filename) {
    if (filename !== ':memory:') mkdirSync(dirname(filename), { recursive: true });
    this.db = new DatabaseSync(filename);
    this.db.exec('PRAGMA busy_timeout = 5000; PRAGMA foreign_keys = ON; PRAGMA journal_mode = WAL;');
    this.db.exec(SCHEMA);
  }

  transaction(operation) {
    this.db.exec('BEGIN IMMEDIATE');
    try {
      const result = operation();
      this.db.exec('COMMIT');
      return result;
    } catch (error) {
      this.db.exec('ROLLBACK');
      throw error;
    }
  }

  close() {
    this.db.close();
  }

  tasks() {
    return this.db.prepare('SELECT * FROM tasks ORDER BY created_at DESC, rowid DESC').all();
  }

  task(id) {
    const row = this.db.prepare('SELECT * FROM tasks WHERE id = ?').get(id);
    if (!row) throw new WorkbenchError(404, 'task_not_found', '找不到该任务。');
    return row;
  }

  createTask(task, content) {
    this.db.prepare('INSERT INTO tasks VALUES (?, ?, ?, ?, 1, ?)')
      .run(task.id, task.config_id, task.task_type, task.mode, task.created_at);
    this.db.prepare('INSERT INTO revisions VALUES (?, 1, NULL, ?, ?)')
      .run(task.id, JSON.stringify(content), task.created_at);
  }

  revision(taskId, revision) {
    const row = this.db.prepare('SELECT * FROM revisions WHERE task_id = ? AND revision = ?').get(taskId, revision);
    if (!row) throw new WorkbenchError(404, 'revision_not_found', '找不到该配置修订。');
    return { ...row, content: JSON.parse(row.content) };
  }

  current(taskId, expectedRevision) {
    const task = this.task(taskId);
    if (task.revision !== expectedRevision) {
      throw new WorkbenchError(409, 'stale_revision', '配置已更新，请重新打开当前修订。', { currentRevision: task.revision });
    }
    return { task, revision: this.revision(taskId, expectedRevision) };
  }

  revisions(taskId) {
    return this.db.prepare(`
      SELECT r.revision, r.parent_revision, r.created_at, c.id AS confirmation_id
      FROM revisions r LEFT JOIN confirmations c USING (task_id, revision)
      WHERE r.task_id = ? ORDER BY r.revision DESC
    `).all(taskId);
  }

  revise(taskId, expectedRevision, content, timestamp) {
    const next = expectedRevision + 1;
    const changed = this.db.prepare('UPDATE tasks SET revision = ? WHERE id = ? AND revision = ?')
      .run(next, taskId, expectedRevision);
    if (!changed.changes) this.current(taskId, expectedRevision);
    this.db.prepare('INSERT INTO revisions VALUES (?, ?, ?, ?, ?)')
      .run(taskId, next, expectedRevision, JSON.stringify(content), timestamp);
    return next;
  }

  confirmation(taskId, revision) {
    const row = this.db.prepare('SELECT event FROM confirmations WHERE task_id = ? AND revision = ?').get(taskId, revision);
    return row ? JSON.parse(row.event) : null;
  }

  confirm(event) {
    this.db.prepare('INSERT INTO confirmations VALUES (?, ?, ?, ?)')
      .run(event.id, event.task_id, event.config_revision, JSON.stringify(event));
  }

  runs(taskId) {
    return this.db.prepare(`
      SELECT id, task_id, config_revision, purpose, status, diagnostic, restart_run_id, started_at, finished_at
      FROM runs WHERE task_id = ? ORDER BY started_at DESC, rowid DESC
    `).all(taskId).map((row) => ({ ...row, diagnostic: JSON.parse(row.diagnostic) }));
  }

  run(taskId, runId) {
    const row = this.db.prepare('SELECT * FROM runs WHERE task_id = ? AND id = ?').get(taskId, runId);
    if (!row) throw new WorkbenchError(404, 'run_not_found', '找不到该运行。');
    return runRow(row);
  }

  runByKey(taskId, key) {
    return runRow(this.db.prepare('SELECT * FROM runs WHERE task_id = ? AND request_key = ?').get(taskId, key));
  }

  startRun(run) {
    if (this.db.prepare("SELECT id FROM runs WHERE task_id = ? AND status = 'running'").get(run.task_id)) {
      throw new WorkbenchError(409, 'run_in_progress', '任务已有建模运行，请等待或明确停止该运行。');
    }
    this.db.prepare(`
      INSERT INTO runs (id, task_id, config_revision, purpose, request_key, request_digest, status,
                        snapshot, restart_run_id, started_at)
      VALUES (?, ?, ?, ?, ?, ?, 'running', ?, ?, ?)
    `).run(run.id, run.task_id, run.snapshot.config_revision, run.purpose, run.request_key,
      run.request_digest, JSON.stringify(run.snapshot), run.restart_run_id, run.started_at);
    return this.run(run.task_id, run.id);
  }

  finishRun(taskId, runId, status, result, diagnostic, timestamp) {
    this.db.prepare(`
      UPDATE runs SET status = ?, result = ?, diagnostic = ?, finished_at = ?
      WHERE task_id = ? AND id = ? AND status = 'running'
    `).run(status, JSON.stringify(result), JSON.stringify(diagnostic), timestamp, taskId, runId);
    return this.run(taskId, runId);
  }

  capabilityReports(runId) {
    return this.db.prepare(`
      SELECT summary, controls_dispatch FROM capability_reports WHERE run_id = ? ORDER BY sequence DESC
    `).all(runId).map((row) => ({ summary: JSON.parse(row.summary), controlsDispatch: row.controls_dispatch === 1 }));
  }

  capabilityReport(runId, sha256) {
    return capabilityReportRow(this.db.prepare(`
      SELECT summary, report_bytes, source_bytes FROM capability_reports WHERE run_id = ? AND sha256 = ?
    `).get(runId, sha256));
  }

  latestCapabilityReport(runId) {
    return capabilityReportRow(this.db.prepare(`
      SELECT summary, report_bytes, source_bytes FROM capability_reports
      WHERE run_id = ? AND controls_dispatch = 1 ORDER BY sequence DESC LIMIT 1
    `).get(runId));
  }

  saveCapabilityReport(runId, { summary, reportBytes, sourceBytes, contentDigest }) {
    const original = this.db.prepare(`
      SELECT 1 FROM capability_reports WHERE run_id = ? AND content_digest = ? AND controls_dispatch = 1
    `).get(runId, contentDigest);
    // Keep byte variants for audit. A re-encoded report has the same place in the evidence history.
    const controlsDispatch = summary.disposition !== 'engineering_only' && !original ? 1 : 0;
    this.db.prepare(`
      INSERT INTO capability_reports (run_id, sha256, content_digest, controls_dispatch, summary, report_bytes, source_bytes)
      VALUES (?, ?, ?, ?, ?, ?, ?)
    `).run(runId, summary.sha256, contentDigest, controlsDispatch, JSON.stringify(summary), reportBytes, sourceBytes);
  }

  saveCapabilityDispatch(runId, bundleDigest, reportSha256, timestamp) {
    this.db.prepare(`
      INSERT INTO capability_dispatches (bundle_digest, run_id, report_sha256, dispatched_at)
      VALUES (?, ?, ?, ?) ON CONFLICT(bundle_digest) DO NOTHING
    `).run(bundleDigest, runId, reportSha256, timestamp);
  }

  hasCapabilityDispatch(runId) {
    return Boolean(this.db.prepare('SELECT 1 FROM capability_dispatches WHERE run_id = ? LIMIT 1').get(runId));
  }

  t5Batch(taskId, revision) {
    const row = this.db.prepare(`
      SELECT batch.record FROM t5_batches AS batch JOIN runs AS run ON run.id = batch.run_id
      WHERE run.task_id = ? AND run.config_revision = ?
    `).get(taskId, revision);
    return row ? JSON.parse(row.record) : null;
  }

  saveT5Batch(runId, record) {
    this.db.prepare('INSERT INTO t5_batches VALUES (?, ?)').run(runId, JSON.stringify(record));
  }

  saveFeedback(record) {
    this.db.prepare('INSERT INTO feedback VALUES (?, ?, ?, ?)')
      .run(record.id, record.task_id, record.draft_revision, JSON.stringify(record));
  }

  feedback(taskId, id) {
    const row = this.db.prepare('SELECT record FROM feedback WHERE task_id = ? AND id = ?').get(taskId, id);
    if (!row) throw new WorkbenchError(404, 'feedback_not_found', '找不到该规则退回记录。');
    return JSON.parse(row.record);
  }

  feedbackList(taskId) {
    return this.db.prepare('SELECT record FROM feedback WHERE task_id = ? ORDER BY draft_revision DESC').all(taskId)
      .map(({ record }) => {
        const info = JSON.parse(record);
        return { ...info, rechecks: this.rechecks(info.id) };
      });
  }

  saveRecheck(record) {
    this.db.prepare('INSERT INTO rechecks VALUES (?, ?, ?, ?)')
      .run(record.id, record.feedback_id, record.run_id, JSON.stringify(record));
  }

  rechecks(feedbackId) {
    return this.db.prepare('SELECT record FROM rechecks WHERE feedback_id = ? ORDER BY rowid').all(feedbackId)
      .map(({ record }) => {
        const recheck = JSON.parse(record);
        const reports = this.db.prepare('SELECT record FROM recheck_reports WHERE recheck_id = ? ORDER BY rowid').all(recheck.id);
        return { ...recheck, reports: reports.map((row) => JSON.parse(row.record)) };
      });
  }

  saveRecheckReport(record) {
    this.db.prepare('INSERT INTO recheck_reports VALUES (?, ?, ?, ?)')
      .run(record.id, record.recheck_id, record.report_ref, JSON.stringify(record));
  }
}
