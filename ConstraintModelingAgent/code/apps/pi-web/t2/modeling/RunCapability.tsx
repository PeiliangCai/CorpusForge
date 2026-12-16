import { useRef, useState } from "react";
import { DetailDisclosure } from "../DetailDisclosure";
import { taskPath } from "./client";
import type { CapabilityOutcome, CapabilityPair, CapabilityProof, CapabilityReport, ModelingLocale, RunDetail } from "./contracts";
import { Button, Time } from "./controls";
import type { Translate } from "./messages";

const dispositions = {
  pass: "capabilityCovered", partial: "capabilityPartial", unsupported: "capabilityUnproven", engineering_only: "capabilityEngineering",
} as const;
const outcomes = {
  numeric_candidate_found: "capabilityNumeric",
  candidate_pending_independent_review: "capabilityQualitative",
  no_feasible_candidate_within_budget: "capabilityBudget",
  unavailable: "capabilityUnavailable",
} as const;

function Pairs({ title, pairs, run, t }: { title: string; pairs: (CapabilityPair | CapabilityProof)[]; run: RunDetail; t: Translate }) {
  const tendencies = new Map(run.snapshot.tendencies.map(item => [item.id, item.originalText]));
  const references = new Map(run.snapshot.confirmed_values.references.map(item => [item.id, item.imageRef]));
  return <div className="t2-model-capability-pairs">
    <h4>{title}</h4>
    <ul className="t2-model-list">
      {pairs.map(pair => {
        const { tendencyId, referenceId } = pair;
        return <li key={JSON.stringify([tendencyId, referenceId])}>
          <p>{tendencies.get(tendencyId) ?? tendencyId}</p>
          <p className="t2-model-muted">{referenceId ? references.get(referenceId) || referenceId : t("capabilityNoReference")}</p>
          {"status" in pair && <>
            <p>{t(outcomes[pair.status])}</p>
            <p className="t2-model-muted">{t("capabilityLesionLabel", { id: pair.lesionId, label: pair.lesionLabel })}</p>
            <dl className="t2-model-inline-definitions"><div><dt>{t("capabilityMaterialDigest")}</dt><dd><code>{pair.sliceSha256}</code></dd></div></dl>
            {pair.independentFindingReviewPending && <p>{t("capabilityVisualPending")}</p>}
          </>}
        </li>;
      })}
    </ul>
  </div>;
}

function coverageText(report: CapabilityReport, t: Translate) {
  return t("capabilityCoverage", { proven: report.coverage.proven.length, required: report.coverage.required.length, missing: report.coverage.missing.length });
}

function ReportDetails({ report, run, locale, t }: { report: CapabilityReport; run: RunDetail; locale: ModelingLocale; t: Translate }) {
  const url = taskPath(run.task_id, `/runs/${encodeURIComponent(run.id)}/capability-reports/${encodeURIComponent(report.sha256)}`);
  return <li className="t2-model-item">
    <div className="t2-model-item-heading"><h3>{t(dispositions[report.disposition])}</h3><Time value={report.received_at} locale={locale} /></div>
    {report.sha256 === run.current_capability_report_sha256 && <p className="t2-model-muted">{t("capabilityUsed")}</p>}
    <p>{coverageText(report, t)}</p>
    <dl className="t2-model-definitions">{Object.entries(outcomes).map(([key, label]) =>
      <div key={key}><dt>{t(label)}</dt><dd>{report.outcomes[key as CapabilityOutcome] ?? 0}</dd></div>)}</dl>
    {report.coverage.proven.length > 0 && <Pairs title={t("capabilityPassedPairs")} pairs={report.coverage.proven} run={run} t={t} />}
    {report.coverage.missing.length > 0 && <Pairs title={t("capabilityMissingPairs")} pairs={report.coverage.missing} run={run} t={t} />}
    <p className="t2-model-muted">{t(report.source_purpose === "preflight" ? "capabilitySourcePreflight" : "capabilitySourceReview")}</p>
    <dl className="t2-model-inline-definitions">
      <div><dt>{t("capabilityMethod")}</dt><dd>{report.scope.method}</dd></div>
      <div><dt>{t("capabilitySourceDigest")}</dt><dd><code>{report.source_sha256}</code></dd></div>
      <div><dt>{t("capabilityReportDigest")}</dt><dd><code>{report.sha256}</code></dd></div>
    </dl>
    <div className="t2-model-actions">
      <a className="t2-button" href={url} download>{t("capabilityOriginal")}</a>
      <a className="t2-button" href={`${url}/source`} download>{t("capabilitySourceOriginal")}</a>
    </div>
  </li>;
}

function UploadReport({ t, disabled, onImport }: { t: Translate; disabled: boolean; onImport: (file: File) => Promise<boolean> }) {
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  async function upload() {
    if (file && await onImport(file)) setFile(null);
  }
  return <div className="t2-model-file-picker">
    <input type="file" hidden ref={input} aria-label={t("capabilityChoose")} accept=".json,application/json" disabled={disabled}
      onChange={event => { setFile(event.currentTarget.files?.[0] ?? null); event.currentTarget.value = ""; }} />
    <div className="t2-model-actions">
      <Button disabled={disabled} onClick={() => input.current?.click()}>{t("capabilityChoose")}</Button>
      <Button disabled={disabled || !file} onClick={upload}>{t("capabilityImport")}</Button>
    </div>
    {file && <p className="t2-model-muted t2-model-text-preview" title={file.name}>{file.name}</p>}
  </div>;
}

export function RunCapability({ run, canImport, dirty, disabled, locale, t, onImport }: {
  run: RunDetail; canImport: boolean; dirty: boolean; disabled: boolean; locale: ModelingLocale; t: Translate; onImport: (file: File) => Promise<boolean>;
}) {
  const reports = run.capability_reports;
  const current = reports.find(report => report.sha256 === run.current_capability_report_sha256) ?? reports[0];
  const display = current ? dispositions[current.disposition] : run.capability_status === "unsupported" ? "unsupported" : "capabilityUnreported";
  return <div className="t2-model-capability">
    <div className="t2-model-item-heading"><h3>{t("capabilityProbe")}</h3><strong data-state={run.capability_status}>{t(display)}</strong></div>
    {current ? <p>{coverageText(current, t)}</p> : canImport && <p className="t2-model-muted">{t("capabilityReportHint")}</p>}
    {current?.coverage.proven.some(pair => pair.independentFindingReviewPending) && <p className="t2-model-note">{t("capabilityVisualPending")}</p>}
    {reports.length > 0 && <DetailDisclosure title={t("capabilityDetails")}>
      <ul className="t2-model-list t2-model-flow">
        {reports.map(report => <ReportDetails key={report.sha256} report={report} run={run} locale={locale} t={t} />)}
      </ul>
    </DetailDisclosure>}
    {canImport ? <UploadReport t={t} disabled={disabled} onImport={onImport} />
      : <p className="t2-model-muted">{t(dirty ? "capabilityDraftBlocked" : "capabilityReadOnly")}</p>}
  </div>;
}
