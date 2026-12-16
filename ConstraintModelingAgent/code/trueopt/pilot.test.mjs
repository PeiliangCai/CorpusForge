import assert from "node:assert/strict";
import { mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { archiveT2Case, inspectTrueOptModel, loadT2Case, TrueOptModelError } from "./adapter.mjs";
import { countModel, pilotCases, verifyCountHistory } from "./pilot-cases.mjs";
import { runPilot } from "./pilot.mjs";
import { loadTrueOpt } from "./upstream.mjs";

async function temporaryArchive(t) {
  const root = await mkdtemp(join(tmpdir(), "corpusforge-trueopt-test-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  return root;
}

const codes = (diagnostics) => diagnostics.map(({ code }) => code);

test("replays the approved project counts and keeps the reported lesion size external to decisions", async (t) => {
  const result = await runPilot(await temporaryArchive(t));
  assert.equal(result.deterministicValidationAndCompilation, true);
  const [counts, med03, ruleChanged, evidenceChanged] = result.cases;
  assert.deepEqual(counts.assessment, {
    status: "candidate_limit_reached",
    diagnostics: [],
    cumulativeCandidates: 130,
    cumulativeSelected: 98,
    shortfall: 2,
    remainingCandidateAllowance: 0,
  });
  assert.deepEqual(counts.diagnostics, []);
  assert.match(counts.latex, /\\min && & h/);
  assert.ok(counts.latex.includes("\\sum_{r=1}^{2} g_{r} \\le C"));
  assert.ok(counts.latex.includes("\\sum_{r=1}^{2} s_{r} + h \\ge T"));
  assert.deepEqual(med03.model.variables, []);
  assert.deepEqual(med03.model.parameters.map(({ id }) => id), ["observedDiameter", "confirmedLower", "confirmedUpper"]);
  assert.ok(med03.latex.includes("a \\le d") && med03.latex.includes("d \\le b"));
  assert.deepEqual(codes(med03.diagnostics), ["no_objective"]);
  assert.equal(med03.assessment.status, "pending_confirmation_and_inputs");
  assert.ok(codes(med03.assessment.diagnostics).includes("missing_confirmed_interval"));
  assert.ok(codes(med03.assessment.diagnostics).includes("missing_physical_spacing"));
  assert.equal(ruleChanged.requirementRevision, med03.requirementRevision);
  assert.deepEqual(ruleChanged.evidenceIds, med03.evidenceIds);
  assert.equal(evidenceChanged.ruleRevision, ruleChanged.ruleRevision);
  assert.equal(evidenceChanged.evidenceIds.length, ruleChanged.evidenceIds.length + 1);
  for (const observed of Object.values(result.t2Archive)) assert.equal(observed, true);
  assert.deepEqual(result.rawArchive, {
    sameModelHash: true,
    sameArtifactId: true,
    rawLoadReturnedRules: false,
    firstRuleRevision: "pilot-rule-1",
    ruleRevisionAfterSecondWriteToSameFile: "pilot-rule-2",
  });

  const probes = result.diagnostics;
  assert.equal(probes.schemaRejectsEmbeddedEvidence.schemaValid, false);
  assert.ok(codes(probes.unknownExpression.diagnostics).includes("unknown_expression"));
  assert.ok(codes(probes.invertedSet.diagnostics).includes("empty_range"));
  assert.equal(probes.invertedVariable.valid, true);
  assert.ok(probes.invertedVariable.latex.includes("130 \\le g_{r} \\le 0"));
  assert.equal(codes(probes.measurementInstanceWithoutData.diagnostics).filter((code) => code === "missing_parameter_data").length, 3);
  assert.equal(probes.wrongMeasurementUnit.upstream.valid, true);
  assert.ok(codes(probes.wrongMeasurementUnit.t2).includes("invalid_measurement_unit"));
  assert.ok(codes(probes.invertedMeasurementFixture.t2).includes("inverted_measurement_interval"));
  assert.deepEqual(codes(probes.cumulativeCandidateLimitExceeded.diagnostics), ["candidate_limit_exceeded"]);
});

test("count rules use independently supplied limits and round history", async () => {
  const requirements = { targetCount: 7, candidateLimit: 9 };
  const rounds = [{ generated: 5, selected: 4 }, { generated: 4, selected: 3 }];
  const check = await inspectTrueOptModel(countModel(requirements, rounds));
  assert.equal(check.valid, true);
  assert.ok(check.latex.includes("T = 7") && check.latex.includes("C = 9"));
  assert.equal(verifyCountHistory(requirements, rounds).status, "target_reached");
  assert.equal(verifyCountHistory(requirements, rounds.slice(0, 1)).status, "needs_more_if_material_available");
  assert.equal(verifyCountHistory(requirements, [{ generated: 1, selected: 2 }]).status, "invalid");
});

test("concurrent retries publish a single immutable version while independent revisions remain readable", async (t) => {
  const root = await temporaryArchive(t);
  const { medCase, revisedRule } = pilotCases();
  const [first, retry, later] = await Promise.all([
    archiveT2Case(root, medCase),
    archiveT2Case(root, medCase),
    archiveT2Case(root, revisedRule),
  ]);
  assert.equal(first.version, retry.version);
  assert.equal(first.artifact.manifest.createdAt, retry.artifact.manifest.createdAt);
  assert.notEqual(first.version, later.version);
  assert.deepEqual((await readdir(root)).sort(), [first.version, later.version].sort());
  assert.deepEqual((await loadT2Case(root, first.version)).context, medCase.context);
  assert.deepEqual((await loadT2Case(root, later.version)).context, revisedRule.context);
});

test("rejects edits to the context, TrueOpt diagnostics, and LaTeX on readback", async (t) => {
  const root = await temporaryArchive(t);
  const { medCase, revisedRule, revisedEvidence } = pilotCases();
  const original = await archiveT2Case(root, medCase);
  const revision = await archiveT2Case(root, revisedRule);
  const sourceRevision = await archiveT2Case(root, revisedEvidence);
  const bundlePath = join(original.root, "bundle.json");
  const manifest = JSON.parse(await readFile(bundlePath, "utf8"));
  manifest.record.context.evidence[0].pdfPage = 4;
  await writeFile(bundlePath, JSON.stringify(manifest));
  await assert.rejects(loadT2Case(root, original.version), /does not match its version/);

  await writeFile(join(revision.artifact.root, "validation.json"), '{"valid":true,"diagnostics":[]}');
  const { loadModelArtifact } = await loadTrueOpt();
  const direct = await loadModelArtifact(join(revision.root, "trueopt"), revision.artifact.manifest.artifactId);
  assert.deepEqual(direct.diagnostics, []);
  await assert.rejects(loadT2Case(root, revision.version), /does not match the T2 archive: validation\.json/);

  await writeFile(join(sourceRevision.artifact.root, "model.tex"), "% edited");
  await assert.rejects(loadT2Case(root, sourceRevision.version), /contents do not match the recorded model hash/);
});

test("a structurally invalid model cannot publish a T2 version", async (t) => {
  const root = await temporaryArchive(t);
  const { medCase } = pilotCases();
  const malformed = { ...medCase, model: { ...medCase.model, medicalEvidence: medCase.context.evidence } };
  await assert.rejects(archiveT2Case(root, malformed), (error) => {
    assert.ok(error instanceof TrueOptModelError);
    assert.ok(codes(error.diagnostics).includes("schema_validation"));
    return true;
  });
  assert.deepEqual(await readdir(root), []);
});
