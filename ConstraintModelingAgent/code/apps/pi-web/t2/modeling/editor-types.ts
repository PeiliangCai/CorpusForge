import type { Config, ModelingLocale, TaskDetail } from "./contracts";
import type { Translate } from "./messages";

export type Notify = (message: string, kind?: "success" | "error" | "busy") => void;
export type Publish = (next: TaskDetail) => void;
export type Transaction = (work: (current: TaskDetail, publish: Publish) => Promise<void>, pending?: string) => Promise<boolean>;

export type EditorProps = {
  task: TaskDetail;
  config: Config;
  locale: ModelingLocale;
  t: Translate;
  disabled: boolean;
  edit: (change: (current: Config) => Config) => void;
  transact: Transaction;
  notify: Notify;
};
