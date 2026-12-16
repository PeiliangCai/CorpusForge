import { useState, type FormEvent } from "react";
import { request, taskPath } from "./client";
import type { Feedback, Recheck, ReviewOutcome, RunDetail, RunSummary, TaskDetail } from "./contracts";
import { Button, Card, DataDetails, Quote, SelectField, TextField, Time, tendencyOptions } from "./controls";
import type { EditorProps } from "./editor-types";
import { runLabel, RunChooser, type RunSelection } from "./RunPanels";

type FeedbackInput = { candidateRef: string; reportRef: string; tendencyId: string; difference: string; ruleId: string };
const emptyFeedback: FeedbackInput = { candidateRef: "", reportRef: "", tendencyId: "", difference: "", ruleId: "" };
const outcomes: ReviewOutcome[] = ["rules_aligned", "difference_remains", "needs_review"];

function FeedbackIntake({ task, t, disabled, transact, notify, runs, run }: EditorProps & { runs: RunSummary[]; run: RunDetail }) {
  const [input, setInput] = useState(emptyFeedback);
  const [generationRunId, setGenerationRunId] = useState(run.id);
  const update = (key: keyof FeedbackInput, value: string) => setInput(current => ({ ...current, [key]: value }));
  const tendency = run.snapshot.tendencies.find(item => item.id === input.tendencyId);
  const rulesVersion = run.binding?.rules_version;
  const ruleOptions = run.result?.rules.filter(rule => (rule.tendencyId ?? rule.tendency_id) === input.tendencyId) ?? [];
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (disabled || !tendency || !rulesVersion) return;
    const saved = await transact(async (current, publish) => {
      const path = taskPath(task.task.id);
      await request(`${path}/feedback`, { method: "POST", json: {
        ...input, revision: current.revision, generationRunId, reviewedRunId: run.id, originalText: tendency.originalText,
        rulesVersion, ruleId: input.ruleId || undefined,
      } });
      const next = await request<TaskDetail>(path);
      publish(next);
      notify(t("feedbackSaved", { revision: next.revision }));
    });
    if (saved) setInput(emptyFeedback);
  };
  return <form onSubmit={submit}>
    <fieldset disabled={disabled} className="t2-model-flow">
      <p className="t2-model-caption t2-model-text-preview" title={rulesVersion}>{t("ruleVersion")} <code>{rulesVersion}</code></p>
      <SelectField label={t("generationRun")} value={generationRunId} options={runs.map(item => [item.id, runLabel(item, t)])} update={setGenerationRunId} />
      <div className="t2-model-fields">
        <TextField label={t("candidate")} value={input.candidateRef} update={value => update("candidateRef", value)} required />
        <TextField label={t("feedbackRef")} value={input.reportRef} update={value => update("reportRef", value)} placeholder={t("feedbackRefHint")} required />
      </div>
      <SelectField label={t("relatedTendency")} value={input.tendencyId} options={tendencyOptions(run.snapshot.tendencies, t)}
        update={tendencyId => setInput(current => ({ ...current, tendencyId, ruleId: "" }))} required />
      {tendency && <div><p className="t2-model-caption">{t("original")}</p><Quote preview>{tendency.originalText}</Quote>
        <DataDetails title={t("original")} value={tendency.originalText} /></div>}
      <TextField label={t("ruleId")} value={input.ruleId} update={value => update("ruleId", value)} placeholder={ruleOptions[0]?.id} />
      <TextField label={t("difference")} rows={3} value={input.difference} update={value => update("difference", value)} required />
      <div className="t2-model-actions"><Button variant="primary" type="submit" disabled={!rulesVersion}>{t("recordFeedback")}</Button></div>
    </fieldset>
  </form>;
}

function T4Review({ task, t, locale, disabled, transact, notify, feedbackId, recheck }: EditorProps & { feedbackId: string; recheck: Recheck }) {
  const [reportRef, setReportRef] = useState("");
  const [outcome, setOutcome] = useState<ReviewOutcome | "">("");
  const [notes, setNotes] = useState("");
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (disabled || !outcome) return;
    const saved = await transact(async (_current, publish) => {
      const path = taskPath(task.task.id);
      await request(`${path}/feedback/${encodeURIComponent(feedbackId)}/rechecks/${encodeURIComponent(recheck.id)}/reports`, {
        method: "POST", json: { reportRef, outcome, notes },
      });
      publish(await request<TaskDetail>(path));
      notify(t("reviewSaved"));
    });
    if (saved) { setReportRef(""); setOutcome(""); setNotes(""); }
  };
  return <div className="t2-model-recheck t2-model-flow">
    <div className="t2-model-item-heading"><h4>{t("recheckVersion", { revision: recheck.recheck_binding.config_revision })}</h4>
      <DataDetails title={t("recheck")} value={recheck} /></div>
    {recheck.reports.length ? <ul className="t2-model-list t2-model-table-list">{recheck.reports.map(report => <li key={report.id}>
      <div><strong>{t(report.outcome)} · {report.report_ref}</strong><Time value={report.reported_at} locale={locale} /></div>
      <DataDetails title={t("notes")} value={{ notes: report.notes, binding: report.binding }} />
    </li>)}</ul> : <p className="t2-model-muted">{t("noReports")}</p>}
    {!task.readOnly && <form onSubmit={submit}>
      <fieldset className="t2-model-flow" disabled={disabled}>
        <div className="t2-model-fields">
          <TextField label={t("recheckReportRef")} value={reportRef} update={setReportRef} required />
          <SelectField<ReviewOutcome | ""> label={t("outcome")} value={outcome} options={[["", t("choose")], ...outcomes.map(key => [key, t(key)] as [ReviewOutcome, string])]}
            update={setOutcome} required />
        </div>
        <TextField label={t("notes")} rows={2} value={notes} update={setNotes} required />
        <div className="t2-model-actions"><Button type="submit">{t("recordReview")}</Button></div>
      </fieldset>
    </form>}
  </div>;
}

function FeedbackRecord({ report, availableRuns, ...props }: EditorProps & { report: Feedback; availableRuns: RunSummary[] }) {
  const { task, config, t, locale, disabled, edit, transact, notify } = props;
  const [recheckRunId, setRecheckRunId] = useState("");
  const resolved = config.feedbackResolutions.find(item => item.feedbackId === report.id)?.text ?? "";
  const existingRuns = new Set(report.rechecks.map(item => item.run_id));
  const eligible = availableRuns.filter(run => run.config_revision === task.task.revision && run.config_revision >= report.draft_revision && !existingRuns.has(run.id));
  const chosen = eligible.find(run => run.id === recheckRunId);
  const updateResolution = (text: string) => edit(current => ({
    ...current, feedbackResolutions: [...current.feedbackResolutions.filter(item => item.feedbackId !== report.id), { feedbackId: report.id, text }],
  }));
  const bind = async () => {
    if (!chosen) return;
    const saved = await transact(async (_current, publish) => {
      const path = taskPath(task.task.id);
      await request(`${path}/feedback/${encodeURIComponent(report.id)}/rechecks`, { method: "POST", json: { runId: chosen.id } });
      publish(await request<TaskDetail>(path));
      notify(t("recheckBound"));
    });
    if (saved) setRecheckRunId("");
  };
  return <article className="t2-model-item t2-model-flow">
    <div className="t2-model-item-heading"><h3>{report.candidate_ref} · {report.report_ref}</h3><Time value={report.reported_at} locale={locale} /></div>
    <Quote preview>{report.original_text}</Quote>
    <p className="t2-model-text-preview" title={report.difference}>{report.difference}</p>
    <DataDetails title={t("originalBindings")} value={{
      generation: report.generation_binding, reviewed: report.reviewed_binding, originalText: report.original_text,
      difference: report.difference, ruleId: report.rule_id,
    }} />
    <fieldset className="t2-model-flow" disabled={disabled || task.revision < report.draft_revision}>
      <TextField label={t("resolution")} rows={2} value={resolved} update={updateResolution} />
      {!task.readOnly && <>
        <p className="t2-model-muted">{t("recheckHelp")}</p>
        <SelectField label={t("recheckRun")} value={chosen?.id ?? ""} disabled={!eligible.length}
          options={[["", t("chooseRun")], ...eligible.map((run): [string, string] => [run.id, runLabel(run, t)])]} update={setRecheckRunId} />
        <div className="t2-model-actions"><Button disabled={!chosen} onClick={bind}>{t("bindRecheck")}</Button></div>
      </>}
    </fieldset>
    {report.rechecks.map(recheck => <T4Review key={recheck.id} {...props} feedbackId={report.id} recheck={recheck} />)}
  </article>;
}

export function FeedbackPanel({ runs, ...props }: EditorProps & { runs: RunSelection }) {
  const { task, t } = props;
  const completed = runs.items.filter(item => item.status === "completed");
  return <div className="t2-model-columns">
    {!task.readOnly && <Card title={t("feedbackIntake")}>
      <RunChooser items={completed} value={runs.summary?.id} onSelect={runs.onSelect} t={t} />
      {runs.error && <p className="t2-model-note" data-tone="warning" role="alert">{runs.error}</p>}
      {!completed.length && <p className="t2-model-muted">{t("noCompletedRun")}</p>}
      {completed.length > 0 && !runs.detail && !runs.error && <p className="t2-model-muted" role="status">{t("runLoading")}</p>}
      {runs.detail?.status === "completed" && <FeedbackIntake key={runs.detail.id} {...props} runs={completed} run={runs.detail} />}
    </Card>}
    <Card title={t("reviewHistory")}>
      {task.feedback.length ? <div className="t2-model-flow">{task.feedback.map(report => <FeedbackRecord key={report.id} {...props} report={report} availableRuns={completed} />)}</div>
        : <p className="t2-model-muted">{t("noFeedback")}</p>}
    </Card>
  </div>;
}
