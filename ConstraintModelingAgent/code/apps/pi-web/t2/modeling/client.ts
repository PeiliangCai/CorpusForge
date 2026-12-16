import type { Config, DefaultStatus, DefaultValue, Diagnostic, Draft, RunSummary } from "./contracts";
import type { Translate } from "./messages";

export class ModelingRequestError extends Error {
  constructor(message: string, public status: number, public code?: string, public details?: unknown) {
    super(message);
  }
}

export async function request<T>(path: string, options: { method?: string; json?: object; file?: File; contentType?: string; signal?: AbortSignal } = {}): Promise<T> {
  const { method = "GET", json, file, contentType, signal } = options;
  const bodyType = json ? "application/json" : contentType;
  const response = await fetch(path, {
    method,
    signal,
    cache: "no-store",
    headers: bodyType ? { "content-type": bodyType } : undefined,
    body: json ? JSON.stringify(json) : file,
  });
  const data = await response.json().catch(() => null);
  if (!response.ok || data === null) {
    throw new ModelingRequestError(data?.message ?? "", response.status, data?.code, data?.details);
  }
  return data as T;
}

export function taskPath(taskId: string, suffix = "") {
  return `/api/tasks/${encodeURIComponent(taskId)}${suffix}`;
}

export function requestDiagnostics(error: unknown): Diagnostic[] {
  if (!(error instanceof ModelingRequestError) || !Array.isArray(error.details)) return [];
  return error.details.filter((item): item is Diagnostic => item && typeof item === "object" && ("message" in item || "code" in item));
}

export function applicableDefaults(config: Config) {
  return config.defaults.filter(({ field }) => {
    const match = field && /^requirements\.(.+)\.[^.]+$/.exec(field);
    return !match || config.requirements.some(({ id }) => id === match[1]);
  });
}

export function defaultInputValue(item: DefaultValue) {
  const value = item.confirmedValue ?? (item.field === "augmentationMode" ? "task_defined" : item.value);
  return typeof value === "object" ? JSON.stringify(value) : String(value ?? "");
}

export function draftPayload(draft: Draft, t: Translate) {
  const defaultDecisions = applicableDefaults(draft.config).flatMap<{ id: string; status: DefaultStatus; value?: unknown }>(item => {
    const choice = draft.defaults[item.id];
    if (!choice) return [];
    const { status, value } = choice;
    if (status !== "overridden") return [{ id: item.id, status }];
    try {
      switch (typeof item.value) {
        case "number": return [{ id: item.id, status, value: value === "" ? null : Number(value) }];
        case "boolean": return [{ id: item.id, status, value: value === "true" }];
        case "object": return [{ id: item.id, status, value: JSON.parse(value) }];
        default: return [{ id: item.id, status, value }];
      }
    } catch {
      throw new Error(t("invalidDefault"));
    }
  });
  return { ...draft.config, defaultDecisions };
}

export function mergeRunSummaries(stored: RunSummary[], observed: RunSummary[]) {
  const byId = new Map(stored.map(run => [run.id, run]));
  for (const run of observed) {
    const known = byId.get(run.id);
    if (!known || known.status === "running") byId.set(run.id, run);
  }
  return [...byId.values()].sort((a, b) => b.started_at.localeCompare(a.started_at));
}
