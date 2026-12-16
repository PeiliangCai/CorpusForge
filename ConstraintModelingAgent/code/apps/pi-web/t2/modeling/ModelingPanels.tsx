"use client";

import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { draftPayload, ModelingRequestError, request, requestDiagnostics, taskPath } from "./client";
import type { Config, DefaultEdit, Diagnostic, Draft, ModelingLocale, ModelingTab, RunDetail, TaskDetail } from "./contracts";
import type { EditorProps, Notify, Transaction } from "./editor-types";
import { diagnosticText, translate } from "./messages";
import { Button, DataDetails, Diagnostics } from "./controls";
import { RequirementsPanel } from "./RequirementsPanel";
import { EvidencePanel } from "./EvidencePanel";
import { HandoffPanel, HistoryPanel } from "./RunPanels";
import { FeedbackPanel } from "./FeedbackPanel";
import { useRuns } from "./useRuns";
import "./modeling.css";

export type { ModelingLocale, ModelingTab, TaskDetail } from "./contracts";

type Props = {
  task: TaskDetail | null;
  tab: ModelingTab;
  locale: ModelingLocale;
  switching?: boolean;
  beforeTaskSwitch: RefObject<(() => Promise<unknown>) | null>;
  onTaskChange: (task: TaskDetail) => void;
  onSelectTab: (tab: ModelingTab) => void;
  notify: Notify;
};

function EditorSession({ task, tab, locale, switching, beforeTaskSwitch, onTaskChange, onSelectTab, notify, requests }:
  Omit<Props, "task"> & { task: TaskDetail; requests: RefObject<Map<string, string>> }) {
  const taskId = task.task.id;
  const t = useMemo(() => translate(locale), [locale]);
  const path = taskPath(taskId);
  const currentTask = useRef(task);
  currentTask.current = task;
  const [draft, setDraft] = useState<Draft | null>(null);
  const draftRef = useRef<Draft | null>(null);
  const [writing, setWriting] = useState(false);
  const writeRef = useRef<Promise<void> | null>(null);
  const [errors, setErrors] = useState<Diagnostic[]>([]);
  const config = draft?.config ?? task.config;
  const stale = draft !== null && draft.revision < task.task.revision;
  const disabled = task.readOnly || writing || Boolean(switching) || stale;

  function updateDraft(next: Draft | null) {
    draftRef.current = next;
    setDraft(next);
  }

  function mutateDraft(apply: (working: Draft) => Draft) {
    if (disabled || writeRef.current) return;
    const base = currentTask.current;
    updateDraft(apply(draftRef.current ?? { revision: base.revision, config: base.config, defaults: {} }));
    if (errors.length) setErrors([]);
  }

  function edit(change: (current: Config) => Config) {
    mutateDraft(working => ({ ...working, config: change(working.config) }));
  }

  function setDefault(id: string, choice: DefaultEdit) {
    mutateDraft(working => ({ ...working, defaults: { ...working.defaults, [id]: choice } }));
  }

  function publish(next: TaskDetail) {
    currentTask.current = next;
    onTaskChange(next);
  }

  async function saveDraft() {
    const base = currentTask.current;
    const pending = draftRef.current;
    if (!pending) return base;
    const next = await request<TaskDetail>(path, { method: "PUT", json: { revision: pending.revision, config: draftPayload(pending, t) } });
    updateDraft(null);
    publish(next);
    return next;
  }

  function errorText(error: unknown) {
    if (error instanceof ModelingRequestError) return diagnosticText(locale, error.code, error.message) || t("requestFailed");
    return error instanceof Error ? error.message : t("requestFailed");
  }

  async function handleError(error: unknown) {
    notify(errorText(error), "error");
    setErrors(requestDiagnostics(error));
    if (error instanceof ModelingRequestError && error.code === "stale_revision") {
      const latest = await request<TaskDetail>(path).catch(() => null);
      if (latest) publish(latest);
    }
  }

  function queue(work: () => Promise<void>, pending?: string) {
    setWriting(true);
    setErrors([]);
    if (pending) notify(pending, "busy");
    const operation = Promise.resolve().then(work).finally(() => {
      writeRef.current = null;
      setWriting(false);
    });
    writeRef.current = operation;
    return operation;
  }

  const transact: Transaction = async (work, pending) => {
    if (writeRef.current || disabled) return false;
    try {
      await queue(async () => work(await saveDraft(), publish), pending);
      return true;
    } catch (error) {
      await handleError(error);
      return false;
    }
  };

  const switchHandler = useRef<() => Promise<void>>(async () => {});
  switchHandler.current = async () => {
    if (writeRef.current) await writeRef.current;
    if (draftRef.current) await queue(async () => { await saveDraft(); });
  };
  useEffect(() => {
    const saveBeforeSwitch = () => switchHandler.current();
    beforeTaskSwitch.current = saveBeforeSwitch;
    return () => { if (beforeTaskSwitch.current === saveBeforeSwitch) beforeTaskSwitch.current = null; };
  }, [beforeTaskSwitch]);

  async function save() {
    if (writeRef.current || switching || task.readOnly) return;
    try {
      await queue(async () => {
        const saved = await saveDraft();
        notify(t("saved", { revision: saved.revision }));
      });
    } catch (error) {
      await handleError(error);
    }
  }

  async function viewRevision(revision?: number) {
    if (writeRef.current || switching) return;
    try {
      await queue(async () => {
        await saveDraft();
        const next = await request<TaskDetail>(revision === undefined ? path : `${path}?revision=${revision}`);
        publish(next);
        runs.selection.onSelect("");
        onSelectTab("requirements");
      });
    } catch (error) {
      await handleError(error);
    }
  }

  const runs = useRuns({ task, tab, t, dirty: Boolean(draft), editing: writing || Boolean(switching), notify, errorText, requests });
  async function importCapability(file: File, run: RunDetail) {
    const base = currentTask.current;
    if (disabled || writeRef.current || draftRef.current || tab !== "handoff" || run.id !== runs.selection.detail?.id
      || run.config_revision !== runs.activeRevision || base.snapshot?.config_revision !== run.config_revision) return false;
    try {
      await queue(async () => {
        const uri = `${path}/runs/${encodeURIComponent(run.id)}/capability-reports?revision=${run.config_revision}`;
        const imported = await request<{ run: RunDetail }>(uri, { method: "POST", file, contentType: "application/json" });
        runs.updateRun(imported.run);
        notify(t("capabilityImported"));
      }, t("capabilityImporting"));
      return true;
    } catch (error) {
      await handleError(error);
      return false;
    }
  }

  const editor: EditorProps = { task, config, locale, t, disabled, edit, transact, notify };
  const showSave = !task.readOnly && (Boolean(draft) || tab === "requirements" || tab === "evidence" || tab === "feedback");
  return <div className="t2-modeling">
    {(showSave || task.readOnly) && <div className="t2-model-toolbar">
      {draft && <span role="status" className="t2-model-muted">{t("unsaved")} · {t("revision", { revision: draft.revision })}</span>}
      {task.readOnly ? <Button disabled={writing || switching} onClick={() => { void viewRevision(); }}>{t("returnCurrent")}</Button>
        : <Button disabled={writing || switching} onClick={save}>{t("save")}</Button>}
    </div>}
    {stale && <div className="t2-model-note" data-tone="warning">
      <p>{t("newerRevision", { revision: draft.revision })}</p>
      <div className="t2-model-actions">
        <DataDetails title={t("viewUnsaved")} value={draft} />
        <Button variant="danger" disabled={writing || switching} onClick={() => { updateDraft(null); setErrors([]); }}>{t("discardUnsaved")}</Button>
      </div>
    </div>}
    <Diagnostics items={errors} title={t("diagnosticsDetails")} locale={locale} t={t} />
    <div className="t2-model-tab" hidden={tab !== "requirements"}><RequirementsPanel {...editor} draft={draft} setDefault={setDefault}
      goToEvidence={() => onSelectTab("evidence")} goToHandoff={() => onSelectTab("handoff")} /></div>
    <div className="t2-model-tab" hidden={tab !== "evidence"}><EvidencePanel {...editor} /></div>
    <div className="t2-model-tab" hidden={tab !== "handoff"}><HandoffPanel {...runs} task={task} t={t} locale={locale} runs={runs.selection}
      capabilityVisible={tab === "handoff" && !switching} dirty={Boolean(draft)} editing={writing || Boolean(switching)} importCapability={importCapability}
      openConfirmation={() => onSelectTab("requirements")} openFeedback={() => onSelectTab("feedback")} /></div>
    <div className="t2-model-tab" hidden={tab !== "feedback"}><FeedbackPanel {...editor} runs={runs.selection} /></div>
    <div className="t2-model-tab" hidden={tab !== "history"}><HistoryPanel task={task} t={t} locale={locale} runs={runs.selection.items}
      editable={!writing && !switching} canStart={runs.canStart} stopping={runs.stopping} showRevision={viewRevision}
      showRun={id => { runs.selection.onSelect(id); onSelectTab("handoff"); }} stop={runs.stop}
      launch={id => { onSelectTab("handoff"); void runs.launch(id); }} /></div>
  </div>;
}

export default function ModelingPanels(props: Props) {
  const requests = useRef(new Map<string, string>());
  return props.task && <EditorSession key={props.task.task.id} {...props} task={props.task} requests={requests} />;
}
