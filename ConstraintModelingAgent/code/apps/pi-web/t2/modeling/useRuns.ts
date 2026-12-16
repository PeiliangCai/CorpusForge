import { useEffect, useRef, useState, type RefObject } from "react";
import { mergeRunSummaries, ModelingRequestError, request, taskPath } from "./client";
import type { ModelingTab, RunDetail, RunSummary, TaskDetail } from "./contracts";
import type { Notify } from "./editor-types";
import type { Translate } from "./messages";

export function useRuns({ task, tab, t, dirty, editing, notify, errorText, requests }: {
  task: TaskDetail; tab: ModelingTab; t: Translate; dirty: boolean; editing: boolean; notify: Notify;
  errorText: (error: unknown) => string; requests: RefObject<Map<string, string>>;
}) {
  const taskId = task.task.id;
  const [observed, setObserved] = useState<RunSummary[]>([]);
  const [observedRevision, setObservedRevision] = useState(0);
  const [selectedRunId, setSelectedRunId] = useState("");
  const selected = useRef("");
  const detailUpdates = useRef(0);
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [detailError, setDetailError] = useState<{ runId: string; message: string } | null>(null);
  const [launching, setLaunching] = useState(false);
  const [stopping, setStopping] = useState<string | null>(null);
  const replay = useRef<{ runId: string; key: string } | null>(null);
  const activeRef = useRef(false), launchingRef = useRef(false), stopRef = useRef<string | null>(null);
  const messages = useRef({ errorText, notify, t });
  messages.current = { errorText, notify, t };
  useEffect(() => {
    activeRef.current = true;
    return () => { activeRef.current = false; };
  }, []);

  const runs = mergeRunSummaries(task.runs, observed);
  const possible = tab === "feedback" ? runs.filter(item => item.status === "completed") : runs;
  const revisionRun = task.readOnly ? possible.find(run => run.config_revision === task.revision) : undefined;
  const summary = possible.find(run => run.id === selectedRunId) ?? revisionRun ?? possible[0];
  const activeRun = runs.some(run => run.status === "running");
  const activeRevision = Math.max(task.task.revision, observedRevision);
  const hasCurrentSnapshot = !task.readOnly && !dirty && task.snapshot?.config_revision === activeRevision;
  const canStart = hasCurrentSnapshot && !launching && !editing && !activeRun;
  const detailVisible = tab === "handoff" || tab === "feedback";
  const runId = summary?.id;
  const runStatus = summary?.status;
  const viewedRun = useRef(runId);
  viewedRun.current = runId;
  const loaded = detail?.id === runId && detail?.status === runStatus;
  const watching = launching || activeRun;

  const replayResult = replay.current && runs.find(run => run.id === replay.current?.runId && run.status !== "running");
  useEffect(() => {
    if (!replayResult || !replay.current) return;
    requests.current.delete(replay.current.key);
    replay.current = null;
    const current = messages.current;
    current.notify(current.t("runFinished", { status: current.t(replayResult.status) }), replayResult.status === "failed" ? "error" : "success");
  }, [replayResult, requests]);

  useEffect(() => {
    if (!watching) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const refresh = async () => {
      try {
        const latest = await request<TaskDetail>(taskPath(taskId), { signal: controller.signal });
        if (controller.signal.aborted) return;
        setObserved(current => mergeRunSummaries(latest.runs, current));
        setObservedRevision(current => Math.max(current, latest.task.revision));
      } catch {
        // A later poll or workbench refresh can recover from transient read failures.
      }
      if (!controller.signal.aborted) timer = setTimeout(refresh, 700);
    };
    void refresh();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [taskId, watching]);

  useEffect(() => {
    if (!detailVisible || !runId) return;
    const controller = new AbortController();
    const update = detailUpdates.current;
    request<RunDetail>(taskPath(taskId, `/runs/${encodeURIComponent(runId)}`), { signal: controller.signal }).then(run => {
      if (controller.signal.aborted || update !== detailUpdates.current) return;
      setDetail(run);
      setObserved(current => mergeRunSummaries([run], current));
      setDetailError(null);
    }).catch(error => {
      if (!controller.signal.aborted && update === detailUpdates.current) setDetailError({ runId, message: messages.current.errorText(error) });
    });
    return () => controller.abort();
  }, [detailVisible, runId, runStatus, task, taskId]);

  function select(id: string) {
    selected.current = id;
    setSelectedRunId(id);
  }

  function updateRun(run: RunDetail) {
    if (!activeRef.current) return;
    setObserved(current => mergeRunSummaries([run], current));
    if (viewedRun.current === run.id) {
      detailUpdates.current += 1;
      setDetail(run);
      setDetailError(null);
    }
  }

  async function launch(restartRunId?: string) {
    if (!canStart || launchingRef.current || !task.snapshot) return;
    const snapshot = task.snapshot;
    const key = `${taskId}:${snapshot.config_digest}:${restartRunId ?? ""}`;
    const requestKey = requests.current.get(key) ?? crypto.randomUUID();
    requests.current.set(key, requestKey);
    launchingRef.current = true;
    setLaunching(true);
    select("");
    notify(t("startingRun"), "busy");
    try {
      const run = await request<RunDetail>(taskPath(taskId, "/runs"), { method: "POST", json: {
        snapshot, purpose: task.task.mode === "fixture" ? "preflight" : "modeling", requestKey, restartRunId,
      } });
      if (run.status === "running") replay.current = { runId: run.id, key };
      else requests.current.delete(key);
      updateRun(run);
      if (activeRef.current && !selected.current) select(run.id);
      if (activeRef.current && run.status !== "running") {
        const current = messages.current;
        current.notify(current.t("runFinished", { status: current.t(run.status) }), run.status === "failed" ? "error" : "success");
      }
    } catch (error) {
      if (error instanceof ModelingRequestError && ![502, 503, 504].includes(error.status)) requests.current.delete(key);
      if (activeRef.current) messages.current.notify(messages.current.errorText(error), "error");
    } finally {
      launchingRef.current = false;
      if (activeRef.current) setLaunching(false);
    }
  }

  async function stop(id: string) {
    if (stopRef.current) return;
    stopRef.current = id;
    setStopping(id);
    try {
      const run = await request<RunDetail>(taskPath(taskId, `/runs/${encodeURIComponent(id)}/stop`), { method: "POST" });
      updateRun(run);
      if (activeRef.current) {
        const current = messages.current;
        current.notify(current.t("runFinished", { status: current.t(run.status) }));
      }
    } catch (error) {
      if (activeRef.current) messages.current.notify(messages.current.errorText(error), "error");
    } finally {
      stopRef.current = null;
      if (activeRef.current) setStopping(null);
    }
  }

  return { selection: { items: runs, summary, detail: loaded ? detail : null, error: detailError?.runId === runId ? detailError?.message ?? "" : "", onSelect: select },
    activeRevision, canStart, hasCurrentSnapshot, launching, stopping, launch, stop, updateRun };
}
