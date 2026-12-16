import { useId, type ButtonHTMLAttributes, type InputHTMLAttributes, type ReactNode } from "react";
import { DetailDisclosure } from "../DetailDisclosure";
import type { Diagnostic, ModelingLocale, Tendency } from "./contracts";
import { diagnosticText, type Translate } from "./messages";

export function Card({ title, action, children, className = "" }: { title: string; action?: ReactNode; children: ReactNode; className?: string }) {
  const id = useId();
  return <section className={`t2-model-card ${className}`} aria-labelledby={id}>
    <header className="t2-model-card-heading"><h2 id={id}>{title}</h2>{action}</header>
    <div className="t2-model-card-body">{children}</div>
  </section>;
}

export function Button({ variant, ...props }: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "link" | "danger" }) {
  const className = variant === "link" ? "t2-link" : `t2-button${variant === "primary" ? " t2-primary" : variant === "danger" ? " t2-model-danger" : ""}`;
  return <button type="button" {...props} className={className} />;
}

export function Field({ label, children }: { label: string; children: (id: string) => ReactNode }) {
  const id = useId();
  return <div className="t2-model-field"><label htmlFor={id}>{label}</label>{children(id)}</div>;
}

export function TextField({ label, value, update, rows, ...options }: {
  label: string; value?: string; update: (value: string) => void; rows?: number; placeholder?: string; required?: boolean; autoComplete?: string;
}) {
  return <Field label={label}>{id => rows ? <textarea id={id} rows={rows} {...options} value={value ?? ""} onChange={event => update(event.target.value)} />
    : <input id={id} {...options} value={value ?? ""} onChange={event => update(event.target.value)} />}</Field>;
}

export function NumberField({ label, value, update, min = 0, ...options }: {
  label: string; value?: number | null; update: (value: number | null) => void;
} & Pick<InputHTMLAttributes<HTMLInputElement>, "min" | "max" | "step">) {
  return <Field label={label}>{id => <input id={id} type="number" min={min} step="any" {...options} value={value ?? ""}
    onChange={event => update(event.target.value === "" ? null : event.target.valueAsNumber)} />}</Field>;
}

export type Option<T extends string = string> = [value: T, label: string];
export function SelectField<T extends string>({ label, value, options, update, disabled, required }: {
  label: string; value?: T; options: Option<T>[]; update: (value: T) => void; disabled?: boolean; required?: boolean;
}) {
  return <Field label={label}>{id => <select id={id} disabled={disabled} required={required} value={value ?? ""} onChange={event => update(event.target.value as T)}>
    {options.map(([key, text]) => <option key={key} value={key}>{text}</option>)}
  </select>}</Field>;
}

export function Checkbox({ label, checked, update, disabled }: {
  label: string; checked: boolean; update: (value: boolean) => void; disabled?: boolean;
}) {
  return <label className="t2-model-checkbox"><input type="checkbox" checked={checked} disabled={disabled} onChange={event => update(event.target.checked)} /><span>{label}</span></label>;
}

export function Code({ value, empty }: { value: unknown; empty?: string }) {
  return <pre className="t2-model-code">{value == null || value === "" ? empty : typeof value === "string" ? value : JSON.stringify(value, null, 2)}</pre>;
}

export function DataDetails({ title, value, empty }: { title: string; value: unknown; empty?: string }) {
  return <DetailDisclosure title={title}><Code value={value} empty={empty} /></DetailDisclosure>;
}

export function Quote({ children, preview = false }: { children: ReactNode; preview?: boolean }) {
  return <blockquote className={`t2-model-quote${preview ? " t2-model-quote-preview" : ""}`}>{children}</blockquote>;
}

export function Diagnostics({ items, title, locale, t, compact = false }: { items?: Diagnostic[]; title: string; locale: ModelingLocale; t: Translate; compact?: boolean }) {
  if (!items?.length) return null;
  const noteworthy = items.some(item => item.severity !== "info");
  const list = (rows: Diagnostic[], quote: boolean) => <ul className="t2-model-diagnostic-list">{rows.map((item, index) =>
    <li key={`${item.code ?? "issue"}-${index}`} data-severity={item.severity}>
      <span>{diagnosticText(locale, item.code, item.message)}</span>
      {quote && (typeof item.requestQuote === "string" || typeof (item.details as { requestQuote?: unknown } | undefined)?.requestQuote === "string")
        && <Quote>{(item.requestQuote ?? (item.details as { requestQuote: string }).requestQuote) as string}</Quote>}
      {quote && item.code && <code>{item.code}</code>}
    </li>)}</ul>;
  return <div className="t2-model-diagnostics" data-noteworthy={noteworthy}>
    <strong>{title} <small>{items.length}</small></strong>
    {!compact && list(items.slice(0, 2), false)}
    <DetailDisclosure title={t("diagnosticsAll")}>
      {list(items, true)}
      <Code value={items} />
    </DetailDisclosure>
  </div>;
}

export function tendencyOptions(items: Tendency[], t: Translate): Option[] {
  return [["", t("chooseTendency")], ...items.map((item): Option => {
    const compact = item.originalText.replace(/\s+/g, " ");
    return [item.id, `${t(item.sourceType)} · ${compact.length > 72 ? `${compact.slice(0, 72)}…` : compact}`];
  })];
}

export function Time({ value, locale }: { value: string; locale: ModelingLocale }) {
  const date = new Date(value);
  const valid = Number.isFinite(date.valueOf());
  return <time dateTime={value} title={value}>{valid ? new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(date) : value}</time>;
}
