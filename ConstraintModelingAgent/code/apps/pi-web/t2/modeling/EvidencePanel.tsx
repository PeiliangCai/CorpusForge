import { useRef, useState, type FormEvent } from "react";
import { DetailDisclosure } from "../DetailDisclosure";
import { request, taskPath } from "./client";
import type { ImageReference, TaskDetail, Tendency, TendencyDecision } from "./contracts";
import { Button, Card, Checkbox, Code, DataDetails, Diagnostics, NumberField, Quote, SelectField, TextField, tendencyOptions } from "./controls";
import type { EditorProps } from "./editor-types";
import type { Translate } from "./messages";

type ManualSource = {
  sourceType: "doctor" | "user";
  sourceRef: string;
  text: string;
  diseaseOrLesion: string;
  modality: string;
  sequenceOrPhase: string;
  applicability: string;
};
const emptySource: ManualSource = { sourceType: "doctor", sourceRef: "", text: "", diseaseOrLesion: "", modality: "", sequenceOrPhase: "", applicability: "" };

function SourceForm({ task, t, disabled, transact, notify }: EditorProps) {
  const [source, setSource] = useState(emptySource);
  const set = <K extends keyof ManualSource>(key: K, value: ManualSource[K]) => setSource(current => ({ ...current, [key]: value }));
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (disabled) return;
    const saved = await transact(async (current, publish) => {
      publish(await request<TaskDetail>(taskPath(task.task.id, "/sources"), { method: "POST", json: { revision: current.revision, ...source } }));
      notify(t("sourceAdded"));
    });
    if (saved) setSource({ ...emptySource, sourceType: source.sourceType });
  };
  return <Card title={t("enterSource")}>
    <form onSubmit={submit}>
      <fieldset className="t2-model-flow" disabled={disabled}>
        <div className="t2-model-fields">
          <SelectField<ManualSource["sourceType"]> label={t("sourceType")} value={source.sourceType} options={[["doctor", t("doctor")], ["user", t("user")]]}
            update={value => set("sourceType", value)} />
          <TextField label={t("location")} value={source.sourceRef} update={value => set("sourceRef", value)} placeholder={t("locationHint")} required />
        </div>
        <TextField label={t("description")} rows={3} value={source.text} update={value => set("text", value)} placeholder={t("originalHint")} required />
        <div className="t2-model-fields">
          <TextField label={t("disease")} value={source.diseaseOrLesion} update={value => set("diseaseOrLesion", value)} />
          <TextField label={t("modality")} value={source.modality} update={value => set("modality", value)} />
          <TextField label={t("phase")} value={source.sequenceOrPhase} update={value => set("sequenceOrPhase", value)} />
          <TextField label={t("applicability")} value={source.applicability} update={value => set("applicability", value)} />
        </div>
        <div className="t2-model-actions"><Button type="submit">{t("addSource")}</Button></div>
      </fieldset>
    </form>
  </Card>;
}

const contextFields = [["diseaseOrLesion", "disease"], ["modality", "modality"], ["sequenceOrPhase", "phase"], ["applicability", "applicability"], ["assertion", "assertion"]] as const;
function contextValues(context: Tendency["context"], t: Translate) {
  return contextFields.flatMap(([key, label]) => {
    const field = context?.[key] as { original_wording?: unknown; value?: unknown } | string | null | undefined;
    const value = typeof field === "string" ? field : field?.original_wording || field?.value;
    return typeof value === "string" && value !== "unknown" && value ? [{ label: t(label), value }] : [];
  });
}

function sourceLocator(source: Tendency["sourceRef"]) {
  return typeof source === "string" ? source : [source?.locator, source?.uri].filter(Boolean).join(" · ");
}

function figureStatus(status: string, t: Translate) {
  if (status === "paired" || status === "not_checked" || status === "no_explicit_reference") return t(status);
  return status === "pending" ? t("pendingFigure") : status;
}

function SourceDetails({ item, t }: { item: Tendency; t: Translate }) {
  const locator = sourceLocator(item.sourceRef);
  return <>
    <DetailDisclosure title={t("sourceContext")}>
      <div className="t2-model-flow">
        <div><h3>{t("original")}</h3><Quote>{item.originalText}</Quote></div>
        {locator && <p className="t2-model-muted">{locator}</p>}
        <dl className="t2-model-inline-definitions">{contextValues(item.context, t).map(({ label, value }) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
        <Code value={{ sourceRef: item.sourceRef, context: item.context, tags: item.tags, provenance: item.provenance, approval: item.approval,
          retention: item.retention, originalFragments: item.originalFragments }} />
      </div>
    </DetailDisclosure>
    {item.figures && <DataDetails title={`${t("figurePosition")} · ${figureStatus(item.figures.status, t)}`} value={item.figures} />}
  </>;
}

function EvidenceRow({ item, selection, t, disabled, update, remove }: {
  item: Tendency; selection?: TendencyDecision; t: Translate; disabled: boolean; update: (patch: Partial<TendencyDecision>) => void; remove: () => void;
}) {
  const { locationSuggestion: suggestion } = item;
  const locator = sourceLocator(item.sourceRef);
  return <li className="t2-model-evidence-row">
    <div className="t2-model-item-heading">
      <div className="t2-model-source-kind"><h3>{t(item.sourceType)}</h3>
        {item.tags?.length ? <p className="t2-model-caption t2-model-text-preview">{item.tags.join(" · ")}</p> : null}</div>
      <Checkbox label={t("useTendency")} checked={selection?.selected ?? false} update={selected => update({ selected })} disabled={disabled} />
    </div>
    <div className={suggestion?.suggestedText ? "t2-model-fields t2-model-source-quotes" : "t2-model-source-quotes"}>
      <div><p className="t2-model-caption">{t("original")}</p><Quote preview>{item.originalText}</Quote></div>
      {suggestion?.suggestedText && <div><p className="t2-model-caption">{t("rewrite")}</p><Quote>{suggestion.suggestedText}</Quote></div>}
    </div>
    {locator && <p className="t2-model-muted t2-model-text-preview" title={locator}>{locator}</p>}
    {suggestion && <p className="t2-model-muted">{suggestion.status === "proposed" ? t("locationGeneralizable") : t("locationClarify")}</p>}
    {suggestion?.proposedBy === "pi" && suggestion.rationale && <DataDetails title={t("piRationale")} value={suggestion.rationale} />}
    {suggestion?.status === "proposed" && suggestion.suggestedText && <Checkbox label={t("useRewrite")} checked={selection?.applyRewrite ?? false}
      update={applyRewrite => update({ applyRewrite })} disabled={disabled} />}
    <div className="t2-model-actions">
      <SourceDetails item={item} t={t} />
      {!disabled && <Button variant="danger" onClick={remove}>{t("removeSource")}</Button>}
    </div>
  </li>;
}

function Sources({ task, config, t, disabled, edit, transact, notify }: EditorProps) {
  const remove = (tendencyId: string) => transact(async (current, publish) => {
    publish(await request<TaskDetail>(taskPath(task.task.id, "/sources"), { method: "DELETE", json: { revision: current.revision, tendencyId } }));
    notify(t("sourceRemoved"));
  });
  const update = (tendencyId: string, patch: Partial<TendencyDecision>) => edit(current => {
    const existing = current.tendencyDecisions.find(item => item.tendencyId === tendencyId);
    const decision = { tendencyId, selected: false, ...existing, ...patch };
    const tendencyDecisions = existing ? current.tendencyDecisions.map(item => item.tendencyId === tendencyId ? decision : item)
      : [...current.tendencyDecisions, decision];
    return { ...current, tendencyDecisions };
  });
  return <Card title={t("sources")}>
    {task.tendencies.length ? <ul className="t2-model-list t2-model-source-list" tabIndex={0} aria-label={t("sources")}>
      {task.tendencies.map(item => <EvidenceRow key={item.id} item={item} selection={config.tendencyDecisions.find(choice => choice.tendencyId === item.id)}
        t={t} disabled={disabled} update={patch => update(item.id, patch)} remove={() => { void remove(item.id); }} />)}
    </ul> : <p className="t2-model-muted">{t("noSources")}</p>}
    {task.background.length > 0 && <DetailDisclosure title={`${t("background")} (${task.background.length})`}>
      <ul className="t2-model-list">{task.background.map(item => <li className="t2-model-evidence-row" key={item.id}>
        <h3>{t(item.sourceType)}</h3><Quote>{item.originalText}</Quote>
        <p>{sourceLocator(item.sourceRef)}</p>
        <Code value={{ source: item.sourceRef, context: item.context, approval: item.approval, figures: item.figures, originalFragments: item.originalFragments }} />
      </li>)}</ul>
    </DetailDisclosure>}
  </Card>;
}

function PackageImport({ task, t, locale, disabled, transact, notify }: EditorProps) {
  const input = useRef<HTMLInputElement>(null);
  const [files, setFiles] = useState<File[]>([]);
  const upload = () => transact(async (initial, publish) => {
    let current = initial;
    for (const [index, file] of files.entries()) {
      const query = new URLSearchParams({ name: file.name, revision: String(current.revision) });
      current = await request<TaskDetail>(taskPath(task.task.id, `/imports?${query}`), { method: "POST", file });
      publish(current);
      setFiles(files.slice(index + 1));
    }
    notify(t("imported", { count: files.length }));
  }, t("importing"));
  return <Card title={t("packages")}>
    {!task.readOnly && <div className="t2-model-file-picker">
      <p className="t2-model-muted">{t("noPackages")}</p>
      <input type="file" hidden ref={input} aria-label={t("selectPackages")} accept=".tar.gz,.tgz,.gz,application/gzip" multiple
        disabled={disabled} onChange={event => { setFiles(Array.from(event.currentTarget.files ?? [])); event.currentTarget.value = ""; }} />
      <div className="t2-model-actions">
        <Button disabled={disabled} onClick={() => input.current?.click()}>{t("chooseFiles")}</Button>
        <Button disabled={disabled || !files.length} onClick={upload}>{t("importPackages")}</Button>
      </div>
      {files.length > 0 && <ul className="t2-model-list t2-model-file-list" aria-label={t("selectPackages")}>{files.map((file, index) =>
        <li key={`${file.name}-${index}`}>{file.name}</li>)}</ul>}
    </div>}
    {task.imports.length > 0 && <ul className="t2-model-list t2-model-imports">{task.imports.map(item => <li key={item.source_digest} className="t2-model-item">
      <h3>{item.name}</h3>
      <Diagnostics items={item.diagnostics} title={t("packageDiagnostics")} locale={locale} t={t} compact />
      <DataDetails title={t("packageVersion")} value={{ name: item.name, sha256: item.source_digest, batchId: item.batchId, documents: item.documents }} />
    </li>)}</ul>}
  </Card>;
}

function ReferenceFields({ item, index, options, t, disabled, change, remove }: {
  item: ImageReference; index: number; options: ReturnType<typeof tendencyOptions>; t: Translate; disabled: boolean;
  change: (patch: Partial<ImageReference>) => void; remove: () => void;
}) {
  const spacing = (axis: 0 | 1, value: number | null) => {
    const pair: [number | null, number | null] = [...(item.pixelSpacingMm ?? [null, null])];
    pair[axis] = value;
    change({ pixelSpacingMm: pair.some(entry => entry !== null) ? pair : null });
  };
  const fields = [["imageRef", "imageRef"], ["annotationRef", "annotation"], ["lesionRef", "lesion"], ["modality", "modality"], ["cancerType", "cancerType"], ["scope", "scope"], ["npzSha256", "referenceNpzSha256"]] as const;
  return <div className="t2-model-item t2-model-flow">
    <div className="t2-model-item-heading"><h3>{t("reference", { count: index + 1 })}</h3>
      {!disabled && <Button variant="danger" onClick={remove}>{t("removeReference")}</Button>}</div>
    <fieldset disabled={disabled} className="t2-model-flow">
      <div className="t2-model-fields">
        {fields.map(([field, label]) => <TextField key={field} label={t(label)} value={item[field]} placeholder={field === "scope" ? t("scopeHint") : undefined}
          update={value => change({ [field]: value })} />)}
        <NumberField label={t("rowSpacing")} value={item.pixelSpacingMm?.[0]} update={value => spacing(0, value)} />
        <NumberField label={t("colSpacing")} value={item.pixelSpacingMm?.[1]} update={value => spacing(1, value)} />
      </div>
      <TextField label={t("imageDescription")} rows={2} value={item.description} update={description => change({ description })} />
      {options.length > 0 && <fieldset className="t2-model-tendency-options">
        <legend>{t("applicableTendencies")}</legend>
        {options.map(([id, label]) => <Checkbox key={id} label={label} checked={item.applicableTendencyIds.includes(id)} update={checked => {
          const ids = item.applicableTendencyIds.filter(value => value !== id);
          change({ applicableTendencyIds: checked ? [...ids, id] : ids });
        }} />)}
      </fieldset>}
    </fieldset>
  </div>;
}

function References({ config, task, t, disabled, edit }: EditorProps) {
  const options = tendencyOptions(task.tendencies, t).slice(1);
  const add = () => {
    const item = { id: crypto.randomUUID(), applicableTendencyIds: [] };
    edit(current => ({ ...current, references: [...current.references, item] }));
  };
  return <Card title={t("references")} action={!task.readOnly && <Button disabled={disabled} onClick={add}>{t("addReference")}</Button>}>
    {config.references.length ? <div className="t2-model-flow">{config.references.map((item, index) => <ReferenceFields key={item.id} item={item} index={index}
      options={options} t={t} disabled={disabled} change={patch => edit(current => ({ ...current, references: current.references.map(reference => reference.id === item.id ? { ...reference, ...patch } : reference) }))}
      remove={() => edit(current => ({ ...current, references: current.references.filter(reference => reference.id !== item.id) }))} />)}</div>
      : <p className="t2-model-muted">{t("noReferences")}</p>}
  </Card>;
}

export function EvidencePanel(props: EditorProps) {
  return <div className="t2-model-columns">
    <div className="t2-model-flow"><Sources {...props} /><References {...props} /></div>
    <div className="t2-model-flow">{!props.task.readOnly && <SourceForm {...props} />}<PackageImport {...props} /></div>
  </div>;
}
