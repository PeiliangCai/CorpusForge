import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { archiveT2Case, inspectTrueOptModel, loadT2Case, trueOptRelease } from "./adapter.mjs";
import { diagnoseDiameterRule, pilotCases, verifyCountHistory } from "./pilot-cases.mjs";
import { loadTrueOpt } from "./upstream.mjs";

function summarize({ version, context, artifact }, includeModel = false) {
  return {
    caseId: context.caseId,
    version,
    modelHash: artifact.manifest.modelHash,
    artifactId: artifact.manifest.artifactId,
    requirementRevision: context.requirementSnapshot.revision,
    ruleRevision: context.verificationRules.revision,
    evidenceIds: context.evidence.map(({ id }) => id),
    diagnostics: artifact.diagnostics,
    assessment: context.assessment,
    ...(includeModel && { model: artifact.document, latex: artifact.latex }),
  };
}

async function probeRawArchive(before, after) {
  const root = await mkdtemp(join(tmpdir(), "corpusforge-trueopt-raw-"));
  try {
    const { createModelArtifact, loadModelArtifact, writeArtifactJson } = await loadTrueOpt();
    const file = "t2-rules.json";
    const first = await createModelArtifact(root, before.model);
    await writeArtifactJson(first.root, file, before.context.verificationRules);
    const a = await loadModelArtifact(root, first.manifest.artifactId);
    const second = await createModelArtifact(root, after.model);
    await writeArtifactJson(second.root, file, after.context.verificationRules);
    const b = await loadModelArtifact(root, second.manifest.artifactId);
    const persisted = JSON.parse(await readFile(join(first.root, file), "utf8"));
    return {
      sameModelHash: a.manifest.modelHash === b.manifest.modelHash,
      sameArtifactId: a.manifest.artifactId === b.manifest.artifactId,
      rawLoadReturnedRules: Object.hasOwn(b, "verificationRules"),
      firstRuleRevision: before.context.verificationRules.revision,
      ruleRevisionAfterSecondWriteToSameFile: persisted.revision,
    };
  } finally {
    await rm(root, { recursive: true, force: true });
  }
}

async function probeDiagnostics(countCase, medCase) {
  const malformed = { ...medCase.model, evidence: medCase.context.evidence };
  const invertedSet = structuredClone(countCase.model);
  [invertedSet.sets[0].lower, invertedSet.sets[0].upper] = [invertedSet.sets[0].upper, invertedSet.sets[0].lower];
  const invertedVariable = structuredClone(countCase.model);
  const generated = invertedVariable.variables[0];
  [generated.lower, generated.upper] = [generated.upper, generated.lower];
  const danglingExpression = structuredClone(countCase.model);
  danglingExpression.constraints[0].right = "missingExpression";
  const wrongUnit = structuredClone(medCase);
  wrongUnit.model.parameters[0].unit = "pixel";
  wrongUnit.context.verificationRules.measurement.unit = "pixel";
  const invertedMeasurement = structuredClone(medCase.context.verificationRules);
  invertedMeasurement.bounds = { lowerMm: 2, upperMm: 1, inclusive: true };
  const overLimit = structuredClone(countCase.context.rounds);
  overLimit[1].generated += 1;
  return {
    schemaRejectsEmbeddedEvidence: await inspectTrueOptModel(malformed),
    unknownExpression: await inspectTrueOptModel(danglingExpression),
    invertedSet: await inspectTrueOptModel(invertedSet),
    invertedVariable: await inspectTrueOptModel(invertedVariable),
    measurementInstanceWithoutData: await inspectTrueOptModel({ ...medCase.model, mode: "instance" }),
    wrongMeasurementUnit: {
      upstream: await inspectTrueOptModel(wrongUnit.model),
      t2: diagnoseDiameterRule(wrongUnit.context.requirementSnapshot, wrongUnit.context.verificationRules),
    },
    invertedMeasurementFixture: {
      inputKind: "synthetic_negative_test",
      bounds: invertedMeasurement.bounds,
      t2: diagnoseDiameterRule(medCase.context.requirementSnapshot, invertedMeasurement),
    },
    cumulativeCandidateLimitExceeded: verifyCountHistory(countCase.context.requirementSnapshot, overLimit),
  };
}

export async function runPilot(base) {
  const { countCase, medCase, revisedRule, revisedEvidence } = pilotCases();
  const counts = await archiveT2Case(base, countCase);
  const med1 = await archiveT2Case(base, medCase);
  const bundlePath = join(med1.root, "bundle.json");
  const oldBundle = await readFile(bundlePath, "utf8");
  const med2 = await archiveT2Case(base, revisedRule);
  const med3 = await archiveT2Case(base, revisedEvidence);
  const repeated = await archiveT2Case(base, medCase);
  const restored = await loadT2Case(base, med1.version);
  const firstCheck = await inspectTrueOptModel(countCase.model);
  const secondCheck = await inspectTrueOptModel(countCase.model);

  return {
    upstream: trueOptRelease,
    runtime: { node: process.version },
    deterministicValidationAndCompilation: JSON.stringify(firstCheck) === JSON.stringify(secondCheck),
    cases: [summarize(counts, true), summarize(restored, true), summarize(med2), summarize(med3)],
    rawArchive: await probeRawArchive(medCase, revisedRule),
    t2Archive: {
      sameModelHash: med1.artifact.manifest.modelHash === med2.artifact.manifest.modelHash &&
        med2.artifact.manifest.modelHash === med3.artifact.manifest.modelHash,
      sameArtifactId: med1.artifact.manifest.artifactId === med2.artifact.manifest.artifactId &&
        med2.artifact.manifest.artifactId === med3.artifact.manifest.artifactId,
      distinctVersions: new Set([med1.version, med2.version, med3.version]).size === 3,
      oldVersionReadBack: restored.version === med1.version &&
        restored.context.verificationRules.revision === med1.context.verificationRules.revision &&
        (await readFile(bundlePath, "utf8")) === oldBundle,
      identicalRetryUsesOldVersion: repeated.version === med1.version,
    },
    diagnostics: await probeDiagnostics(countCase, medCase),
  };
}

async function main() {
  const [command = "run", providedRoot, version, ...extra] = process.argv.slice(2);
  if (extra.length || (command === "run" && version) || (command === "read" && (!providedRoot || !version)) ||
      !["run", "read"].includes(command)) {
    throw new Error("Usage: node pilot.mjs [run [archiveDirectory] | read archiveDirectory version]");
  }
  const base = providedRoot ? resolve(providedRoot) : await mkdtemp(join(tmpdir(), "corpusforge-t2-pilot-"));
  const result = command === "run" ? { archiveDirectory: base, ...(await runPilot(base)) } : await loadT2Case(base, version);
  process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  await main();
}
