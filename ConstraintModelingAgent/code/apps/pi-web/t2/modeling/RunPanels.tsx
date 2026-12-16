import type { ModelingLocale, RunDetail, RunSummary, TaskDetail } from "./contracts";
import { Button, Card, DataDetails, Diagnostics, SelectField, Time } from "./controls";
import { taskPath } from "./client";
import type { Translate } from "./messages";
import { RunCapability } from "./RunCapability";

export type RunSelection = {
  items: RunSummary[];
  summary?: RunSummary;
  detail: RunDetail | null;
  error: string;
  onSelect: (id: string) => void;
};

export function runLabel(run: RunSummary, t: Translate) {
  return `${t("revision", { revision: run.config_revision })} · ${t(run.status)} · ${run.id.slice(0, 8)}`;
}

export function RunChooser({ items, value, onSelect, t, disabled }: { items: RunSummary[]; value?: string; onSelect: (id: string) => void; t: Translate; disabled?: boolean }) {
  if (!items.length) return null;
  return <SelectField label={t("chooseRun")} value={value} options={items.map(run => [run.id, runLabel(run, t)])} update={onSelect} disabled={disabled} />;
}

export function HandoffPanel({ task, activeRevision, t, locale, runs, canStart, hasCurrentSnapshot, launching, stopping, launch, stop,
  openConfirmation, openFeedback, capabilityVisible, dirty, editing, importCapability }: {
  task: TaskDetail; activeRevision: number; t: Translate; locale: ModelingLocale; runs: RunSelection; canStart: boolean; hasCurrentSnapshot: boolean; launching: boolean;
  stopping: string | null; launch: (restartRunId?: string) => void; stop: (id: string) => void; openConfirmation: () => void; openFeedback: () => void;
  capabilityVisible: boolean; dirty: boolean; editing: boolean; importCapability: (file: File, run: RunDetail) => Promise<boolean>;
}) {
  const run = runs.detail;
  const { summary } = runs;
  const result = run?.result;
  const activeRun = runs.items.find(item => item.status === "running");
  const completed = run?.status === "completed" && result && run.binding;
  const currentConfirmedRun = hasCurrentSnapshot && run?.config_revision === activeRevision;
  function handoff(purpose: "review" | "preflight" | "dispatch") {
    return taskPath(task.task.id, `/handoffs/${encodeURIComponent(run!.id)}?purpose=${purpose}`);
  }
  return <div className="t2-model-columns">
    <Card title={t("run")}>
      {!task.readOnly && <div className="t2-model-actions">
        <Button variant="primary" disabled={!canStart} onClick={() => launch()}>{t(task.task.mode === "fixture" ? "preflight" : "start")}</Button>
        {activeRun && <Button disabled={stopping === activeRun.id} onClick={() => stop(activeRun.id)}>{t("stopRun")}</Button>}
        {summary && (summary.status === "stopped" || summary.status === "failed") && <Button disabled={!canStart} onClick={() => launch(summary.id)}>{t("restart")}</Button>}
      </div>}
      {!task.readOnly && !activeRun && !launching && !hasCurrentSnapshot && <div className="t2-model-actions">
        <p className="t2-model-muted">{t("needConfirmation")}</p><Button variant="link" onClick={openConfirmation}>{t("openConfirmation")}</Button>
      </div>}
      {launching && !activeRun && <p className="t2-model-muted" role="status">{t("startingRun")}</p>}
      <RunChooser items={runs.items} value={summary?.id} onSelect={runs.onSelect} t={t} disabled={editing} />
      {!summary && !launching && <p className="t2-model-muted">{t("noRuns")}</p>}
      {summary && <ul className="t2-model-list t2-model-run-ledger"><li className="t2-model-item">
        <div className="t2-model-item-heading"><h3>{runLabel(summary, t)}</h3><Time value={summary.finished_at ?? summary.started_at} locale={locale} /></div>
        <p className="t2-model-muted">{t(summary.purpose === "preflight" ? "purposePreflight" : "purposeModeling")}</p>
        <Diagnostics items={summary.diagnostic ? [summary.diagnostic] : undefined} title={t("runDiagnostics")} locale={locale} t={t} />
      </li></ul>}
    </Card>
    <Card title={t("handoff")}>
      {runs.error && <p className="t2-model-note" data-tone="warning" role="alert">{runs.error}</p>}
      {summary && !run && !runs.error && <p className="t2-model-muted" role="status">{t("runLoading")}</p>}
      {!summary && <p className="t2-model-muted">{t("noRuns")}</p>}
      {run && !completed && <p className="t2-model-muted">{t(run.status)}</p>}
      {completed && <>
        <dl className="t2-model-definitions t2-model-run-checks">
          <div><dt>{t("modelValidation")}</dt><dd data-state={result.modelValid ? "pass" : "pending"}>{t(result.modelValid ? "pass" : "pending")}</dd></div>
          <div><dt>{t("methodCapability")}</dt><dd data-state={result.capabilityStatus}>{t(result.capabilityStatus === "pending" ? "awaitVerification" : result.capabilityStatus)}</dd>
            {run.capability_reports.length > 0 && <small className="t2-model-caption">{t("capabilityModelingOrigin")}</small>}</div>
        </dl>
        <div className="t2-model-actions">
          <a className="t2-button" href={handoff("review")} download>{t("reviewBundle")}</a>
          {run.purpose === "preflight" && <a className="t2-button" href={handoff("preflight")} download>{t("preflightBundle")}</a>}
          {currentConfirmedRun && !editing && task.task.mode === "real" && run.generation_ready && result.modelValid && run.capability_status === "pass"
            && <a className="t2-button t2-primary" href={handoff("dispatch")} download>{t("dispatchBundle")}</a>}
        </div>
        <div className="t2-model-actions">
          <DataDetails title={t("modelAndRules")} value={{ model: result.model, rules: result.rules }} />
          <DataDetails title={t("binding")} value={run.binding} />
          {!task.readOnly && <Button variant="link" onClick={openFeedback}>{t("openFeedback")}</Button>}
        </div>
        <Diagnostics items={result.diagnostics} title={t("modelDiagnostics")} locale={locale} t={t} />
        {capabilityVisible && <RunCapability key={run.id} run={run} t={t} locale={locale} canImport={currentConfirmedRun} dirty={dirty}
          disabled={editing} onImport={file => importCapability(file, run)} />}
      </>}
    </Card>
  </div>;
}

export function HistoryPanel({ task, t, locale, runs, editable, canStart, stopping, showRevision, showRun, stop, launch }: {
  task: TaskDetail; t: Translate; locale: ModelingLocale; runs: RunSummary[]; editable: boolean; canStart: boolean;
  stopping: string | null; showRevision: (revision: number) => void; showRun: (id: string) => void;
  stop: (id: string) => void; launch: (restartRunId?: string) => void;
}) {
  return <div className="t2-model-columns">
    <Card title={t("revisionHistory")}>
      <ul className="t2-model-list t2-model-table-list" tabIndex={0} aria-label={t("revisionHistory")}>{task.history.map(item => <li key={item.revision}>
        <div><strong>{t("revision", { revision: item.revision })} · {t(item.confirmation_id ? "confirmed" : "draft")}</strong>
          <Time value={item.created_at} locale={locale} /></div>
        <Button aria-current={item.revision === task.revision ? "true" : undefined} disabled={!editable || item.revision === task.revision}
          onClick={() => showRevision(item.revision)}>{t(item.revision === task.revision ? "viewing" : "viewConfig")}</Button>
      </li>)}</ul>
    </Card>
    <Card title={t("runHistory")}>
      {runs.length ? <ul className="t2-model-list t2-model-table-list" tabIndex={0} aria-label={t("runHistory")}>{runs.map(run => <li key={run.id}>
        <div><strong>{runLabel(run, t)}</strong><Time value={run.finished_at ?? run.started_at} locale={locale} /></div>
        <div className="t2-model-actions"><Button onClick={() => showRun(run.id)}>{t("viewRun")}</Button>
          {run.status === "running" ? <Button disabled={stopping === run.id} onClick={() => stop(run.id)}>{t("stopRun")}</Button>
            : (run.status === "stopped" || run.status === "failed") && !task.readOnly && <Button disabled={!canStart} onClick={() => launch(run.id)}>{t("restart")}</Button>}
        </div>
      </li>)}</ul> : <p className="t2-model-muted">{t("noRuns")}</p>}
    </Card>
  </div>;
}
