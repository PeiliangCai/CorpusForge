import { readFile } from 'node:fs/promises';
import { pathToFileURL } from 'node:url';
import { isObject, digest } from './workbench-config.mjs';
import {
  invalidHandoff, isGenerationReady, packageHandoff as packageOriginalHandoff, parseHandoff,
  requireHandoffConsumer, sealHandoff, viewHandoff,
} from './handoff-format.mjs';
import { validateT3CapabilityReport } from './capability-validation.mjs';

export {
  HANDOFF_SCHEMA, SNAPSHOT_SCHEMA, hasEngineeringEvidence, isEngineeringSource, isGenerationReady,
  makeSnapshot, matchingConfirmation, serializeHandoff, snapshotDigest, versionBinding,
} from './handoff-format.mjs';

const CAPABILITY_EVIDENCE_SCHEMA = 't2-verified-t3-capability-1';

export function capabilityReportSummary(validated, receivedAt) {
  const { report, reportDigest, sourceDigest, disposition, coverage } = validated;
  const scope = {
    method: report.settings.method,
    settings: report.settings,
    materials: report.materials,
    cases: coverage.proven.map(({ tendencyId, referenceId, sliceSha256, lesionId, lesionLabel, localization }) => ({
      tendencyId, referenceId, sliceSha256, lesionId, lesionLabel, ...(localization && { localization }),
    })),
  };
  return {
    sha256: reportDigest, source_sha256: sourceDigest, source_purpose: report.t2_handoff.purpose,
    binding: report.binding, engineering_only: report.engineering_only,
    disposition, outcomes: report.outcomes, coverage, scope, received_at: receivedAt,
  };
}

export function packageHandoff(run, confirmation, purpose, capabilityReport) {
  const original = packageOriginalHandoff(run, confirmation, purpose);
  if (purpose !== 'dispatch' || !capabilityReport) return original;
  const { bundle_digest: _digest, ...payload } = original;
  const { summary, reportBytes, sourceBytes } = capabilityReport;
  return sealHandoff({
    ...payload,
    generation_ready: true,
    capability_evidence: {
      schema_version: CAPABILITY_EVIDENCE_SCHEMA, ...summary,
      report_base64: reportBytes.toString('base64'), source_base64: sourceBytes.toString('base64'),
    },
  });
}

function decodeBytes(value) {
  if (typeof value !== 'string' || !value.length) throw invalidHandoff();
  const result = Buffer.from(value, 'base64');
  if (result.toString('base64') !== value) throw invalidHandoff();
  return result;
}

function verifyCapabilityEvidence(payload) {
  const {
    capability_evidence: evidence, purpose, generation_ready: _ready, bundle_digest: _digest, ...dispatchVersion
  } = payload;
  if (purpose !== 'dispatch' || !isObject(evidence) || evidence.schema_version !== CAPABILITY_EVIDENCE_SCHEMA
    || typeof evidence.received_at !== 'string' || !Number.isFinite(Date.parse(evidence.received_at))) {
    throw invalidHandoff();
  }

  const { schema_version: _schema, report_base64, source_base64, ...summary } = evidence;
  const sourceBytes = decodeBytes(source_base64);
  const originalBundle = parseHandoff(sourceBytes);
  const {
    purpose: sourcePurpose, generation_ready: sourceReady, bundle_digest: _sourceDigest, ...sourceVersion
  } = originalBundle;
  if (sourcePurpose !== 'review' || sourceReady !== false || Object.hasOwn(originalBundle, 'capability_evidence')
    || digest(sourceVersion) !== digest(dispatchVersion)) {
    throw invalidHandoff();
  }

  let validated;
  try {
    validated = validateT3CapabilityReport({ originalBundle, reportBytes: decodeBytes(report_base64), sourceBytes });
  } catch {
    throw invalidHandoff();
  }
  if (!validated.dispatchEligible || digest(capabilityReportSummary(validated, summary.received_at)) !== digest(summary)) {
    throw invalidHandoff();
  }
  return summary;
}

export function readHandoff(source, { consumer, purpose = 'review', expectedBinding } = {}) {
  requireHandoffConsumer(consumer);
  const payload = parseHandoff(source);
  const capabilityEvidence = Object.hasOwn(payload, 'capability_evidence') ? verifyCapabilityEvidence(payload) : undefined;
  const ready = payload.purpose === 'dispatch' && isGenerationReady(
    { ...payload.run, snapshot: payload.snapshot, result: payload.artifacts },
    capabilityEvidence ? 'pass' : payload.artifacts.capabilityStatus,
  );
  if (payload.generation_ready !== ready || (capabilityEvidence && !ready)) throw invalidHandoff();
  return viewHandoff(payload, { consumer, purpose, expectedBinding, capabilityEvidence });
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [consumer, filename, purpose = 'review'] = process.argv.slice(2);
  if (!filename) {
    console.error('用法 npm run handoff:read -- T3|T4 <交接包路径> [review|preflight|dispatch]');
    process.exitCode = 1;
  } else {
    try {
      const view = readHandoff(await readFile(filename), { consumer, purpose });
      console.log(JSON.stringify(view, null, 2));
    } catch (error) {
      console.error(error.message);
      process.exitCode = 1;
    }
  }
}
