import { useState } from "react";
import { DetailDisclosure } from "../DetailDisclosure";
import { applicableDefaults, defaultInputValue, request, taskPath } from "./client";
import type { Comparator, Config, DefaultEdit, DefaultValue, Draft, ProposalConflict, Requirement, RequirementKind, Share, TaskDetail } from "./contracts";
import { Button, Card, Checkbox, Code, DataDetails, Diagnostics, Field, NumberField, SelectField, TextField, Time, tendencyOptions, type Option } from "./controls";
import type { EditorProps } from "./editor-types";
import type { Translate } from "./messages";

const kinds: RequirementKind[] = ["preserve_finding", "measurement_range", "strengthen_finding", "batch_share", "clarify"];
const comparators: Exclude<Comparator, "">[] = ["eq", "ge", "le"];
const emptyEdits: Draft["defaults"] = {};

function ReadingSetup({ task, config, t, disabled, edit, transact, notify }: EditorProps) {
  const set = <K extends keyof Config>(key: K, value: Config[K]) => edit(current => ({ ...current, [key]: value }));
  const propose = () => transact(async (current, publish) => {
    const next = await request<TaskDetail>(taskPath(task.task.id, "/proposal"), { method: "POST", json: { revision: current.revision } });
    publish(next);
    const needsReview = next.proposalDiagnostics?.some(item => item.severity === "error");
    notify(t(needsReview ? "proposalNeedsReview" : "proposed", { revision: next.revision }), needsReview ? "error" : "success");
  }, t("proposing"));
  return <Card title={t("readings")}>
    <fieldset className="t2-model-flow" disabled={disabled}>
      <TextField label={t("requestText")} rows={5} value={config.requestText} update={value => set("requestText", value)} />
      <div className="t2-model-fields t2-model-reading-fields">
        <TextField label={t("readingInput")} value={config.readingInput} update={value => set("readingInput", value)} />
        <TextField label={t("readingOutput")} value={config.readingOutput} update={value => set("readingOutput", value)} />
        <TextField label={t("trainingModel")} value={config.trainingModel} update={value => set("trainingModel", value)} />
        <div className="t2-model-fields t2-model-number-pair">
          <NumberField label={t("targetCount")} value={config.targetCount} step="1" update={value => set("targetCount", value)} />
          <NumberField label={t("candidateLimit")} value={config.candidateLimit} step="1" update={value => set("candidateLimit", value)} />
        </div>
      </div>
      <div className="t2-model-actions"><Button onClick={propose} disabled={!config.requestText.trim()}>{t("propose")}</Button></div>
    </fieldset>
  </Card>;
}

function ShareFields({ value, update, t }: { value: Share; update: (patch: Partial<Share>) => void; t: Translate }) {
  return <div className="t2-model-fields t2-model-share-fields">
    <NumberField label={t("share")} value={value.targetShare} max={1} update={targetShare => update({ targetShare })} />
    <SelectField<Comparator> label={t("comparator")} value={value.comparator} options={[["", t("choose")], ...comparators.map((key): Option<Comparator> => [key, t(key)])]}
      update={comparator => update({ comparator })} />
    <NumberField label={t("tolerance")} value={value.tolerance} max={1} update={tolerance => update({ tolerance })} />
  </div>;
}

function MetricEditor({ item, options, t, disabled, update, remove }: {
  item: Requirement; options: Option[]; t: Translate; disabled: boolean; update: (patch: Partial<Requirement>) => void; remove: () => void;
}) {
  return <article className="t2-model-item">
    <fieldset className="t2-model-flow" disabled={disabled}>
      <div className="t2-model-fields">
        <TextField label={t("metricName")} value={item.label} update={label => update({ label })} />
        <SelectField<RequirementKind> label={t("metricType")} value={item.kind} options={kinds.map(kind => [kind, t(kind)])}
          update={kind => update({ kind })} />
      </div>
      <SelectField label={t("relatedTendency")} value={item.tendencyId} options={options} update={tendencyId => update({ tendencyId })} />
      {item.kind === "measurement_range" ? <div className="t2-model-fields">
        <TextField label={t("metric")} value={item.metric} placeholder={t("diameter")} update={metric => update({ metric })} />
        <TextField label={t("unit")} value={item.unit} placeholder="mm" update={unit => update({ unit })} />
        <NumberField label={t("lower")} value={item.lower} update={lower => update({ lower })} />
        <NumberField label={t("upper")} value={item.upper} update={upper => update({ upper })} />
      </div> : item.kind === "batch_share" ? <ShareFields value={item} update={update} t={t} />
        : <TextField label={t(item.kind === "clarify" ? "clarification" : "criterion")} rows={2} value={item.criterion} update={criterion => update({ criterion })} />}
    </fieldset>
    <div className="t2-model-actions t2-model-item-actions">
      <DetailDisclosure title={t("relatedQuote")}>
        {disabled ? <Code value={item.requestQuote} empty={t("missing")} />
          : <TextField label={t("requestQuote")} rows={5} value={item.requestQuote} update={requestQuote => update({ requestQuote })} />}
      </DetailDisclosure>
      {!disabled && <Button variant="danger" onClick={remove}>{t("deleteMetric")}</Button>}
    </div>
  </article>;
}

function SuggestionConflict({ conflict, t, disabled, resolve }: {
  conflict: ProposalConflict; t: Translate; disabled: boolean; resolve: (resolution: "adopt" | "keep") => void;
}) {
  const label = conflict.kind === "field" ? t(conflict.key) : conflict.current?.label ?? conflict.proposed?.label ?? conflict.key;
  const smallValues = [conflict.current, conflict.proposed].every(value => value === null || typeof value === "number"
    || typeof value === "string" && value.length <= 80 && !value.includes("\n"));
  return <article className="t2-model-item t2-model-conflict">
    <h3>{t("proposalConflict")} · {label}</h3>
    {smallValues ? <dl className="t2-model-definitions">
      <div><dt>{t("currentValue")}</dt><dd>{conflict.current == null || conflict.current === "" ? t("missing") : String(conflict.current)}</dd></div>
      <div><dt>{t("proposedValue")}</dt><dd>{conflict.proposed == null || conflict.proposed === "" ? t("missing") : String(conflict.proposed)}</dd></div>
    </dl> : <div className="t2-model-actions">
      <DataDetails title={t("currentValue")} value={conflict.current} empty={t("missing")} />
      <DataDetails title={t("proposedValue")} value={conflict.proposed} empty={t("missing")} />
    </div>}
    <div className="t2-model-actions">
      <Button disabled={disabled} onClick={() => resolve("adopt")}>{t("adopt")}</Button>
      <Button disabled={disabled} onClick={() => resolve("keep")}>{t("keep")}</Button>
    </div>
  </article>;
}

function Metrics({ task, config, locale, t, disabled, edit, transact, notify }: EditorProps) {
  const options = tendencyOptions(task.tendencies, t);
  const resolve = (conflictId: string, resolution: "adopt" | "keep") => transact(async (current, publish) => {
    publish(await request<TaskDetail>(taskPath(task.task.id, "/proposal/resolve"), {
      method: "POST", json: { revision: current.revision, conflictId, resolution },
    }));
    notify(t("conflictResolved"));
  });
  const add = () => {
    const item: Requirement = { id: crypto.randomUUID(), label: "", kind: "preserve_finding", tendencyId: "" };
    edit(current => ({ ...current, requirements: [...current.requirements, item] }));
  };
  return <Card title={t("metrics")} action={!task.readOnly && <Button disabled={disabled} onClick={add}>{t("addMetric")}</Button>}>
    <Diagnostics items={task.proposalDiagnostics} title={t("proposalDiagnostics")} locale={locale} t={t} />
    {task.proposalConflicts?.map(conflict => <SuggestionConflict key={conflict.id} conflict={conflict} t={t} disabled={disabled}
      resolve={resolution => { void resolve(conflict.id, resolution); }} />)}
    {config.distribution && <article className="t2-model-item">
      <div className="t2-model-item-heading"><h3>{t("distribution")}</h3>
        {!task.readOnly && <Button variant="danger" disabled={disabled} onClick={() => edit(current => ({ ...current, distribution: null }))}>{t("removeDistribution")}</Button>}</div>
      <fieldset className="t2-model-flow" disabled={disabled}>
        <SelectField label={t("relatedTendency")} value={config.distribution.tendencyId} options={options}
          update={tendencyId => edit(current => ({ ...current, distribution: { ...current.distribution, tendencyId } }))} />
        <ShareFields value={config.distribution} t={t} update={patch => edit(current => ({ ...current, distribution: { ...current.distribution, ...patch } }))} />
      </fieldset>
    </article>}
    {config.requirements.length ? <div className="t2-model-flow">{config.requirements.map(item =>
      <MetricEditor key={item.id} item={item} options={options} t={t} disabled={disabled}
        update={patch => edit(current => ({ ...current, requirements: current.requirements.map(metric => metric.id === item.id ? { ...metric, ...patch } : metric) }))}
        remove={() => edit(current => ({ ...current, requirements: current.requirements.filter(metric => metric.id !== item.id) }))} />)}</div>
      : <p className="t2-model-muted">{t("noMetrics")}</p>}
  </Card>;
}

function DefaultRow({ item, value, update, t, disabled }: { item: DefaultValue; value?: DefaultEdit; update: (edit: DefaultEdit) => void; t: Translate; disabled: boolean }) {
  const decision: DefaultEdit = value ?? { status: item.status, value: defaultInputValue(item) };
  const read = (input: unknown) => typeof input === "boolean" ? t(input ? "yes" : "no") : String(input ?? t("missing"));
  const augmentation = item.field === "augmentationMode";
  const suggestion = augmentation ? t(item.value === "task_defined" ? "modeTaskDefined" : "modePreserve") : read(item.value);
  const explicitValue = (next: string) => update({ ...decision, value: next });
  const complex = typeof item.value === "object" && item.value !== null;
  return <div className="t2-model-item">
    <h3>{augmentation ? t("augmentationMode") : item.label}</h3>
    {complex ? <DataDetails title={t("suggestedValue")} value={item.value} />
      : <dl className="t2-model-inline-definitions"><div><dt>{t("suggestedValue")}</dt><dd>{suggestion}</dd></div></dl>}
    <fieldset className="t2-model-flow" disabled={disabled}>
      <SelectField label={t("decision")} value={decision.status} options={[["pending", t("pending")], ["accepted", t("accepted")], ["overridden", t("overridden")]]}
        update={status => update({ ...decision, status })} />
      {decision.status === "overridden" && (augmentation
        ? <SelectField label={t("explicitValue")} value={decision.value} options={[["preserve_finding", t("modePreserve")], ["task_defined", t("modeTaskDefined")]]} update={explicitValue} />
        : typeof item.value === "boolean" ? <SelectField label={t("explicitValue")} value={decision.value} options={[["true", t("yes")], ["false", t("no")]]} update={explicitValue} />
          : typeof item.value === "number" ? <Field label={t("explicitValue")}>{id => <input id={id} type="number" step="any" value={decision.value} onChange={event => explicitValue(event.target.value)} />}</Field>
            : <TextField label={t("explicitValue")} rows={complex ? 3 : undefined} value={decision.value} update={explicitValue} />)}
    </fieldset>
  </div>;
}

function ConfirmationPanel({ task, config, locale, t, disabled, edits, transact, notify, goToEvidence, goToHandoff }: EditorProps & {
  edits: Draft["defaults"]; goToEvidence: () => void; goToHandoff: () => void;
}) {
  const [actor, setActor] = useState("");
  const [ack, setAck] = useState<{ revision: number; config: Config; edits: Draft["defaults"] } | null>(null);
  const acknowledged = ack?.revision === task.revision && ack.config === config && ack.edits === edits;
  const confirmLabel = t(task.task.mode === "fixture" ? "confirmFixture" : "confirmReal");
  const issues = task.issues.filter(issue => {
    if (issue.code === "missing_request" && config.requestText.trim()) return false;
    if (issue.code === "missing_source" && config.tendencyDecisions.some(item => item.selected)) return false;
    if (issue.code === "unresolved_default" && typeof issue.defaultId === "string" && edits[issue.defaultId]?.status && edits[issue.defaultId].status !== "pending") return false;
    return true;
  });
  const submit = () => transact(async (current, publish) => {
    if (!acknowledged) return;
    const next = await request<TaskDetail>(taskPath(task.task.id, "/confirm"), {
      method: "POST", json: { revision: current.revision, actor, acknowledge: true },
    });
    publish(next);
    setAck(null);
    notify(t("confirmDone", { revision: next.revision }));
  });
  const confirmed = task.confirmation && config === task.config && edits === emptyEdits ? task.confirmation : null;
  return <Card title={t("reviewConfirmation")}>
    {confirmed ? <>
      <p className="t2-model-confirmed"><span aria-hidden="true" />{t("confirmed")} · {confirmed.actor_source === "local_operator" ? t("localOperator") : confirmed.actor} · <Time value={confirmed.confirmed_at} locale={locale} /></p>
      <div className="t2-model-actions">
        <DataDetails title={t("revisionBinding")} value={{ confirmation: task.confirmation, snapshot: task.snapshot }} />
        {!task.readOnly && <Button onClick={goToHandoff}>{t("handoff")}</Button>}
      </div>
    </> : <>
      <Diagnostics items={issues} title={t("issues")} locale={locale} t={t} />
      {issues.some(item => item.code === "missing_source") && <div className="t2-model-actions"><Button variant="link" onClick={goToEvidence}>{t("addEvidence")}</Button></div>}
      {!task.readOnly && <fieldset className="t2-model-flow" disabled={disabled}>
        <TextField label={t("actor")} value={actor} update={setActor} placeholder={t("localOperator")} autoComplete="off" />
        <Checkbox label={t("acknowledge")} checked={acknowledged} update={checked => setAck(checked ? { revision: task.revision, config, edits } : null)} />
        <div className="t2-model-actions"><Button variant="primary" disabled={!acknowledged} onClick={submit}>{confirmLabel}</Button></div>
      </fieldset>}
    </>}
  </Card>;
}

export function RequirementsPanel(props: EditorProps & {
  draft: Draft | null; setDefault: (id: string, edit: DefaultEdit) => void; goToEvidence: () => void; goToHandoff: () => void;
}) {
  const { task, config, t, draft, disabled, setDefault } = props;
  const edits = draft?.defaults ?? emptyEdits;
  return <>
    <div className="t2-model-columns">
      <div className="t2-model-flow">
        <ReadingSetup {...props} />
        <Metrics {...props} />
      </div>
      <div className="t2-model-flow">
        <Card title={t("defaults")}>
          {applicableDefaults(config).map(item => <DefaultRow key={item.id} item={item} value={edits[item.id]}
            update={choice => setDefault(item.id, choice)} t={t} disabled={disabled} />)}
        </Card>
        <ConfirmationPanel {...props} edits={edits} />
      </div>
    </div>
  </>;
}
