"""Exercise the formal batch with T2 workbench exports and a public annotated CT slice."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from scipy.ndimage import binary_erosion

from IntegrationAndEvaluation.code import check_delivery as delivery
from IntegrationAndEvaluation.code.task_batch import _outcome, run_batch


PUBLIC_CASE = delivery.T3 / "evidence/msd-colon-219/input"
MAKE_DISPATCH = """
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { once } from 'node:events';
import { copyFile, mkdir, readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { serializeHandoff } from './ConstraintModelingAgent/code/src/handoff.mjs';
import { WorkbenchStore } from './ConstraintModelingAgent/code/src/store.mjs';
import { Workbench } from './ConstraintModelingAgent/code/src/workbench.mjs';
import { createWorkbenchServer } from './ConstraintModelingAgent/code/src/server.mjs';

const [out, python, ...liveCases] = process.argv.slice(1);
const t3 = join(process.cwd(), 'RegionAugmentationEngine/code');
const original = join(t3, 'evidence/msd-colon-219/input');
const readJson = async path => JSON.parse(await readFile(path, 'utf8'));
const { materials: [template] } = await readJson(join(original, 'materials.json'));
const cases = [
  { name: 'numeric', input: join(out, 'constrained'), lower: 79.30, upper: 79.32, limit: 6, controls: 3, margin: 2 },
  { name: 'limit', input: join(out, 'constrained'), lower: 79.30, upper: 79.32, limit: 1, controls: 3, margin: 2 },
  { name: 'pending', input: original, lower: 79.8, upper: 81.3, limit: 6 },
  { name: 'rule-gap', input: original, lower: 79.8, upper: 81.3, limit: 6, text: '同一病灶最大轴位长径为 79.0 至 81.0 毫米。' },
  { name: 'unknown-format', input: original, lower: 79.8, upper: 81.3, limit: 6, format: '开发未定义格式' },
];
const store = new WorkbenchStore(liveCases.length ? join(out, 'workbench.sqlite') : ':memory:');
const modelingOptions = { pi: false, artifactDirectory: join(out, 'modeling') };
const service = liveCases.length ? createWorkbenchServer({ database: ':memory:', store, modelingOptions }) : null;
try {
  const workbench = service?.workbench ?? new Workbench({ store, modelingOptions });
  const outputs = {};
  for (const spec of cases.filter(({ name }) => !service || liveCases.includes(name))) {
    const directory = join(out, spec.name);
    await mkdir(directory);
    const { case_id: caseId, slice, baseline_measurement: baseline } = await readJson(join(spec.input, 'source.json'));
    const { task } = workbench.createTask({ taskType: '公开 CT 任务批次开发验证', mode: 'real',
      requestText: `候选同一病灶最大轴位长径为 ${spec.lower} 至 ${spec.upper} 毫米。目标交付 2 组图文对。累计候选上限 ${spec.limit}。` });
    let draft = await workbench.addSource(task.id, { revision: workbench.task(task.id).revision, sourceType: 'user',
      text: spec.text ?? '同一病灶最大轴位长径以毫米为单位测量。',
      sourceRef: { locator: '独立工程操作者的测量规则', uri: 'https://registry.opendata.aws/msd/' },
      modality: 'CT', diseaseOrLesion: '结肠肿瘤', sequenceOrPhase: '单张轴位切片' });
    const tendencyId = draft.tendencies.at(-1).id;
    const [lesion] = template.lesions;
    const reference = { id: template.id, lesionRef: lesion.id, modality: 'CT', cancerType: '结肠肿瘤', scope: '单张轴位切片',
      imageRef: `msd://Task10_Colon/${caseId}/axial/${slice.axial_index_zero_based}`,
      annotationRef: `msd://Task10_Colon/${caseId}/label/${slice.axial_index_zero_based}`,
      pixelSpacingMm: slice.spacing_mm_rc, npzSha256: slice.sha256, applicableTendencyIds: [tendencyId] };
    draft = workbench.save(task.id, { revision: draft.revision, config: {
      readingInput: '公开 CT 轴位切片和标注', readingOutput: spec.format ?? 'measurement', trainingModel: '开发回归',
      targetCount: 2, candidateLimit: spec.limit, references: [reference],
      requirements: [{ id: 'diameter', label: '同灶最大轴位长径', kind: 'measurement_range', tendencyId,
        metric: 'max_axial_diameter', lower: spec.lower, upper: spec.upper, unit: 'mm' }],
      defaultDecisions: [{ id: 'augmentation-mode', status: 'accepted' }],
    } });
    const version = workbench.confirm(task.id, { revision: draft.revision, actor: 'T5 开发回归', acknowledge: true });
    const run = await workbench.startRun(task.id, { snapshot: version.snapshot, purpose: 'modeling', requestKey: 'batch-test' });
    assert.ok(run.result?.modelValid, JSON.stringify(run.result?.diagnostics ?? run.diagnostic));
    const review = join(directory, 'review.json');
    const materials = join(directory, 'materials.json');
    const finding = spec.name === 'rule-gap' ? { status: 'present',
      basis: `公开病灶标注的独立轴位长径 ${baseline.independent_diameter_mm} mm 位于原句区间。` } : Object.values(lesion.findings)[0];
    const material = { ...template, t2_reference: { image_ref: reference.imageRef,
      annotation_ref: reference.annotationRef, cancer_type: reference.cancerType },
      lesions: [{ ...lesion, findings: { [tendencyId]: finding } }] };
    await copyFile(join(spec.input, template.slice), join(directory, template.slice));
    await copyFile(join(spec.input, template.provenance), join(directory, template.provenance));
    await writeFile(materials, JSON.stringify({ schema_version: 't3-materials-1', materials: [material] }));
    await writeFile(review, serializeHandoff(workbench.handoff(task.id, run.id, 'review')));
    if (service) {
      outputs[spec.name] = { taskId: task.id, runId: run.id, materials };
      continue;
    }
    const report = execFileSync(python, ['-m', 'region_augmentation', 'capability', '--t2-handoff', review,
      '--materials', materials, '--out', join(directory, 'capability'), '--method', 'mscea', '--seed', '11',
      '--budget', '60', '--population', '10', '--controls', String(spec.controls ?? 8),
      '--margin-px', String(spec.margin ?? 6)], { cwd: t3, encoding: 'utf8', timeout: 60_000 }).trim();
    const response = workbench.reportCapability(task.id, run.id, await readFile(report));
    assert.equal(response.report.disposition, 'pass', JSON.stringify(response.report));
    await writeFile(join(directory, 'dispatch.json'), serializeHandoff(workbench.handoff(task.id, run.id, 'dispatch')));
  }
  if (service) {
    service.server.listen(0, '127.0.0.1');
    await once(service.server, 'listening');
    console.log(JSON.stringify({ origin: `http://127.0.0.1:${service.server.address().port}`, outputs }));
    process.stdin.resume();
    await once(process.stdin, 'end');
    await new Promise((resolve, reject) => service.server.close(error => error ? reject(error) : resolve()));
  }
} finally {
  store.close();
}
"""


def read_json(path):
    return json.loads(path.read_bytes())


def constrain_ct(out):
    out.mkdir()
    with np.load(PUBLIC_CASE / "slice.npz", allow_pickle=False) as source:
        arrays = {key: source[key] for key in source.files}
    original_target = arrays["lesion_labels"] == 1
    allowed = original_target.copy()
    # The single contour-control point needs a 1-pixel interpolation margin.
    allowed[246:249, 85:88] = True
    core = binary_erosion(allowed, structure=np.ones((3, 3)))
    assert not np.any(core & ~original_target)
    path = out / "slice.npz"
    np.savez_compressed(path, **arrays, allowed_mask=allowed)
    with np.load(path, allow_pickle=False) as constrained:
        for key, original in arrays.items():
            assert constrained[key].dtype == original.dtype and np.array_equal(constrained[key], original)
    provenance = read_json(PUBLIC_CASE / "source.json")
    updated_sha = sha256(path.read_bytes()).hexdigest()
    provenance["engineering_allowed_region"] = {
        "source_slice_sha256": provenance["slice"]["sha256"], "derived_container_sha256": updated_sha,
        "rule": "Source label 1 with a 3x3 interpolation window centered at row 247, column 86",
    }
    provenance["slice"]["sha256"] = updated_sha
    (out / "source.json").write_text(json.dumps(provenance, ensure_ascii=False), encoding="utf-8")


class TaskBatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        constrain_ct(cls.root / "constrained")
        env = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        subprocess.run(["node", "--input-type=module", "--eval", MAKE_DISPATCH, str(cls.root), sys.executable],
                       cwd=delivery.REPO, env=env, timeout=180, check=True)

    def run_case(self, name, **overrides):
        options = {
            "dispatch": self.root / name / "dispatch.json", "materials": self.root / name / "materials.json",
            "out": Path(self.work.name), "batch_id": name, "method": "mscea", "seed": 11,
            "budget": 60, "population": 10, "first_count": 1,
        }
        return run_batch(**(options | overrides))

    def setUp(self):
        self.work = TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.out = Path(self.work.name)

    def test_official_delivery_reuses_one_batch_across_concurrent_callers(self):
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(self.run_case, "numeric")
            second = executor.submit(self.run_case, "numeric")
            result = first.result()
            self.assertEqual(second.result(), result)
        self.assertEqual((result["status"], result["delivery_status"], result["qualified_pairs"]), ("delivered", "complete", 2))
        self.assertEqual([row["new_pair_count"] for row in result["round_evidence"]], [1, 0, 1])
        self.assertTrue(all(row["t3_feedback_received"] for row in result["round_evidence"]))
        self.assertEqual(result["counts"]["generated_candidate_count"], 3)
        self.assertEqual(result["counts"]["remaining_candidate_limit"], 3)
        status = read_json(self.out / "t3/status.json")
        self.assertEqual((status["selected_count"], status["unchanged_candidate_count"]), (2, 1))
        self.assertEqual(len(status["rounds"]), 3)
        proof = read_json(self.out / result["delivery_check"])
        archive = self.out / result["delivery_zip"]
        copied = shutil.copyfile(archive, self.out / "copied.zip")
        self.assertEqual(delivery.check_delivery(copied)["selected_count"], 2)
        self.assertEqual(sha256(archive.read_bytes()).hexdigest(), proof["archive_sha256"])
        self.assertEqual(proof["t2_dispatch"]["scope"]["settings"]["margin_px"], 2)
        source, = proof["t2_dispatch"]["selected_tendency_sources"]
        self.assertEqual(source["source_type"], "user")
        self.assertEqual(source["source_reference"]["locator"], "独立工程操作者的测量规则")
        self.assertEqual(proof["t2_dispatch"]["background"], [])
        current = delivery.read_delivery(archive)
        pair_ids = {pair["pair_id"] for pair in current["pairs"]}
        self.assertEqual(len(pair_ids), 2)
        for pair in current["pairs"]:
            self.assertEqual(pair["facts"]["spacing_mm"], [0.703125, 0.703125])
            self.assertEqual(pair["facts"]["changed_permitted_neighbor_pixels"], 0)
            self.assertEqual(pair["caption"]["measurements"]["max_axial_diameter"]["unit"], "mm")

    def test_interrupted_selection_receipt_is_reused_and_limit_is_reported(self):
        receipt = self.out / "t4/round-1/feedback.json"

        class DispatchChanged(Exception):
            pass

        def recheck():
            if receipt.exists():
                raise DispatchChanged("current dispatch was withdrawn")

        with self.assertRaisesRegex(DispatchChanged, "withdrawn"):
            self.run_case("limit", recheck=recheck)
        self.assertFalse((self.out / "batch-result.json").exists())
        first_status = read_json(self.out / "t3/status.json")
        self.assertFalse(first_status["rounds"][0]["feedback_received"])
        candidate_manifest = self.out / "t3" / first_status["rounds"][0]["details"]["manifest"]
        archive = receipt.parent / "delivery.zip"
        saved = {path: path.read_bytes() for path in (candidate_manifest, archive, receipt)}
        with self.assertRaisesRegex(ValueError, "existing batch evidence differs"):
            self.run_case("limit", budget=59)
        # The durable ledger also covers interruption before T3 publishes its status.
        (self.out / "t3/status.json").unlink()
        result = self.run_case("limit")
        for path, old in saved.items():
            self.assertEqual(path.read_bytes(), old)
        self.assertEqual(result["status"], "candidate_limit_reached")
        self.assertEqual(result["delivery_status"], "partial")
        self.assertEqual((result["qualified_pairs"], result["counts"]["missing_count"],
                          result["counts"]["remaining_candidate_limit"]), (1, 1, 0))
        receipt.write_text("{}\n", encoding="utf-8")
        previous = (self.out / "batch-result.json").read_bytes()
        with self.assertRaisesRegex(ValueError, "selection receipt differs"):
            self.run_case("limit")
        self.assertEqual((self.out / "batch-result.json").read_bytes(), previous)

    def test_unreviewed_neighbor_pixels_remain_pending(self):
        result = self.run_case("pending")
        self.assertEqual((result["status"], result["qualified_pairs"], result["rounds"]), ("pending_review", 0, 1))
        self.assertIsNone(result["delivery_zip"])
        self.assertIsNone(result["t2_request"])
        self.assertFalse(result["round_evidence"][0]["t3_feedback_received"])
        report = read_json(self.out / result["medical_review"]["previous_report"])
        self.assertEqual(report["review_counts"]["pending_review"], 1)
        candidate, = report["reviews"]
        self.assertIn("unannotated_neighboring_structures_unverified", candidate["reasons"])
        self.assertEqual(candidate["observations"], [])
        self.assertEqual(delivery.check_delivery(self.out / result["evidence_zip"])["selected_count"], 0)

    def test_native_rule_gap_payload_remains_bound_to_actual_screening(self):
        result = self.run_case("rule-gap")
        self.assertEqual((result["status"], result["qualified_pairs"]), ("rule_gap", 0))
        item, = result["feedback"]
        report = read_json(self.out / item["screening_report"])
        feedback, = report["rule_feedback"]
        self.assertEqual(result["t2_request"], feedback["t2_request"])
        self.assertEqual(result["t2_request"]["generationRunId"], result["binding"]["run_id"])
        self.assertEqual(result["t2_request"]["candidateRef"], report["reviews"][0]["candidate_id"])
        self.assertIn("original_diameter_interval_omitted", report["reviews"][0]["reasons"])
        self.assertIn("79.0 至 81.0 毫米", result["t2_request"]["difference"])
        self.assertFalse(result["round_evidence"][0]["t3_feedback_received"])

    def test_zero_candidates_keep_unused_quota_after_an_actual_supplement(self):
        result = self.run_case("pending", budget=1)
        self.assertEqual((result["status"], result["stop_reason"]), ("no_candidates", "search_exhausted_without_new_candidate"))
        self.assertEqual((result["rounds"], result["qualified_pairs"], result["counts"]["remaining_candidate_limit"]), (2, 0, 6))
        self.assertEqual([row["generated_candidate_count"] for row in result["round_evidence"]], [0, 0])
        self.assertIsNone(result["delivery_zip"])
        self.assertEqual(delivery.check_delivery(self.out / result["evidence_zip"])["generated_candidate_count"], 0)

    def test_missing_material_and_unknown_confirmed_format_preserve_quota(self):
        empty = self.out / "empty.json"
        empty.write_text('{"schema_version":"t3-materials-1","materials":[]}', encoding="utf-8")
        no_material = self.run_case("pending", materials=empty, out=self.out / "no-material")
        self.assertEqual((no_material["status"], no_material["rounds"]), ("material_unavailable", 0))
        format_gap = self.run_case("unknown-format", out=self.out / "format-gap")
        self.assertEqual((format_gap["status"], format_gap["stop_reason"]), ("rule_gap", "unsupported_reading_output"))
        self.assertIn("开发未定义格式", format_gap["summary"]["shortfall_reasons"][0])
        self.assertEqual(format_gap["counts"]["remaining_candidate_limit"], 6)
        self.assertFalse((self.out / "format-gap/t3/ledger.sqlite").exists())

    def test_full_pair_count_preserves_distribution_outcome(self):
        summary = {"rule_review_required": False, "missing_count": 0}
        for share, expected in (
            ("met", ("delivered", "target_reached")),
            ("pending_review", ("pending_review", "distribution_pending_review")),
            ("unmet", ("partial_delivery", "distribution_unmet")),
            ("undefined", ("partial_delivery", "distribution_unmet")),
        ):
            with self.subTest(share=share):
                self.assertEqual(_outcome({**summary, "distribution": [{"status": share}]}), expected)


if __name__ == "__main__":
    unittest.main()
