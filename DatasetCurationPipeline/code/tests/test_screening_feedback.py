"""A controlled rule omission and its native T2 workbench recheck."""

import json
from pathlib import Path
from shutil import copyfile, which
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from dataset_curation.screening import ScreeningError, read_t2_handoff, screen_round

from test_screening_reviews import FINDINGS, REPO, independent_fixture, load, save


T2_CODE = REPO / "ConstraintModelingAgent/code"
T3_CODE = REPO / "RegionAugmentationEngine/code"


_WORKBENCH = """
import { createHash } from 'node:crypto';
import { readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { buildModel } from './src/modeling.mjs';
import { WorkbenchStore } from './src/store.mjs';
import { Workbench } from './src/workbench.mjs';

const [root, phase] = process.argv.slice(1);
const file = (name) => join(root, name);
const write = async (name, payload) => writeFile(file(name), JSON.stringify(payload, null, 2));
const read = async (name) => JSON.parse(await readFile(file(name), 'utf8'));
const store = new WorkbenchStore(file('t2.sqlite'));
const actor = 'T4 工程测试确认操作者';
const omitted = { buildModel: async (...args) => {
  const normal = await buildModel(...args);
  const rule = normal.rules.find(({ kind }) => kind === 'preserve_finding');
  rule.review.observableChecks = rule.review.observableChecks.filter(({ concept }) => concept !== 'clear_margin');
  rule.review.criterion = '在原图与候选的同一病灶上核对椭圆形。';
  return normal;
}};
const workbench = new Workbench({ store, ...(phase === 'initial' && { modeling: omitted }) });
const confirm = (id, draft) => workbench.confirm(id, { revision: draft.revision, actor, acknowledge: true });
const run = async (id, confirmed) => {
  const result = await workbench.startRun(id, { snapshot: confirmed.snapshot, purpose: 'preflight', requestKey: `T4-${phase}` });
  if (result.status !== 'completed' || !result.result.modelValid) {
    throw new Error(JSON.stringify(result.diagnostic ?? result.result?.diagnostics));
  }
  return result;
};

try {
  if (phase === 'initial') {
    const draft = workbench.createTask({ mode: 'fixture', taskType: '读片图文对数据增广',
      requestText: '工程样例。对合成轴位 CT 参考切片做局部增广。' });
    const { id } = draft.task;
    const withSource = await workbench.addSource(id, { revision: draft.revision, sourceType: 'user',
      sourceRef: { locator: 'T4 工程规则遗漏测试原文来源' },
      text: '本合成病例的同一病灶呈椭圆形，边界清楚。', modality: 'CT', diseaseOrLesion: '合成结节',
      sequenceOrPhase: '单张轴位切片' });
    const tendencyId = withSource.tendencies[0].id;
    const digest = createHash('sha256').update(await readFile(file('fixture-slice.npz'))).digest('hex');
    const configured = workbench.save(id, { revision: withSource.revision, config: {
      defaultDecisions: [{ id: 'augmentation-mode', status: 'accepted' }],
      readingInput: '合成轴位 CT 单切片及同一病灶标注', readingOutput: '征象短句', trainingModel: '工程示例模型',
      targetCount: 1, candidateLimit: 2,
      references: [{ id: 'fixture', imageRef: 'fixture://slice/t4-recheck', annotationRef: 'fixture://mask/t4-recheck',
        lesionRef: 'fixture-lesion-1', modality: 'CT', cancerType: '合成结节', scope: '单张轴位切片',
        applicableTendencyIds: [tendencyId], pixelSpacingMm: [0.84, 0.75], npzSha256: digest }],
      requirements: [{ id: 'joint', kind: 'preserve_finding', label: '整条核对', tendencyId,
        criterion: '在原图与候选的同一病灶上同时核对椭圆形和边界清楚。' }],
    } });
    const generated = await run(id, confirm(id, configured));
    await write('initial-t2.json', workbench.handoff(id, generated.id, 'preflight'));
    await write('ids.json', { id, tendencyId });
  } else if (phase === 'resolve') {
    const { id } = await read('ids.json');
    const request = await read('t4-request.json');
    const returned = workbench.reportFeedback(id, request);
    const draft = workbench.task(id);
    const configured = workbench.save(id, { revision: draft.revision, config: {
      requirements: draft.config.requirements.map((item) => ({ ...item,
        criterion: '在相同窗设下由阅片者同时核对同一病灶的椭圆形和清楚边界，保留两项的观察依据。' })),
      feedbackResolutions: [{ feedbackId: returned.id, text: '恢复遗失的清楚边界规则，核对整条描述。' }],
    } });
    const revised = await run(id, confirm(id, configured));
    const recheck = workbench.bindRecheck(id, returned.id, { runId: revised.id });
    await write('resolved-t2.json', workbench.handoff(id, revised.id, 'review'));
    await write('t2-hold.json', returned);
    await write('t2-recheck.json', recheck);
  } else if (phase === 'record') {
    const { id } = await read('ids.json');
    const binding = await read('t2-recheck.json');
    await write('t2-recorded-result.json', workbench.reportRecheck(id, binding.feedback_id, binding.id, await read('t4-recheck.json')));
  }
} finally {
  store.close();
}
"""


def _run(command, cwd):
    process = subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False, timeout=90)
    if process.returncode:
        raise RuntimeError(f"{command[0]} exited {process.returncode}\n{process.stdout}\n{process.stderr}")
    return process.stdout.strip()


def run_feedback_roundtrip(root):
    """Emit the controlled hold and recheck artefacts under an empty destination."""
    root = Path(root).resolve()
    root.mkdir(exist_ok=True, parents=True)
    copyfile(FINDINGS / "inputs/fixture-slice.npz", root / "fixture-slice.npz")
    _run(["node", "--input-type=module", "--eval", _WORKBENCH, str(root), "initial"], T2_CODE)
    ids = load(root / "ids.json")
    materials = {
        "schema_version": "t3-materials-1", "materials": [{
            "id": "fixture", "slice": "fixture-slice.npz", "material_kind": "synthetic", "scope": "single_axial_slice",
            "modality": "CT", "provenance": {"kind": "synthetic_fixture", "reference": "T4 工程规则遗漏测试"},
            "annotation_source": "合成输入二维轮廓标签", "display_window": [-125, 125],
            "t2_reference": {"image_ref": "fixture://slice/t4-recheck", "annotation_ref": "fixture://mask/t4-recheck", "cancer_type": "合成结节"},
            "lesions": [{"id": "fixture-lesion-1", "label": 1, "findings": {ids["tendencyId"]: {
                "status": "present", "basis": "合成输入左侧目标的工程设置。"}}},
                {"id": "fixture-lesion-2", "label": 2, "findings": {}}],
        }],
    }
    save(root / "materials.json", materials)
    _run([sys.executable, "-m", "region_augmentation", "batch", "--t2-handoff", str(root / "initial-t2.json"),
          "--t2-purpose", "preflight", "--materials", str(root / "materials.json"), "--out", str(root / "t3-batch"),
          "--batch-id", "t4-feedback-recheck", "--round-id", "initial", "--method", "mscea", "--seed", "11",
          "--budget", "60", "--count", "1", "--top-k", "1"], T3_CODE)
    round_record = load(root / "t3-batch/status.json")["rounds"][0]
    manifest = root / "t3-batch" / round_record["details"]["manifest"]
    save(root / "initial-observations.json", independent_fixture(manifest))
    initial = screen_round(manifest, observations=root / "initial-observations.json")
    save(root / "initial-screening.json", initial)
    feedback, = initial["rule_feedback"]
    save(root / "t4-request.json", feedback["t2_request"])
    _run(["node", "--input-type=module", "--eval", _WORKBENCH, str(root), "resolve"], T2_CODE)
    revised_source = root / "resolved-t2.json"
    version = read_t2_handoff(revised_source)["binding"]
    revised_observations = independent_fixture(manifest, binding=version)
    save(root / "recheck-observations.json", revised_observations)
    result = screen_round(manifest, observations=root / "recheck-observations.json", revised_rule_source=revised_source,
                          previous_report=root / "initial-screening.json")
    save(root / "rechecked-screening.json", result)
    recheck, = result["rechecks"]
    save(root / "t4-recheck.json", recheck["t2_report"])
    _run(["node", "--input-type=module", "--eval", _WORKBENCH, str(root), "record"], T2_CODE)
    return manifest, initial, result


@unittest.skipUnless(which("node"), "T2's official workbench requires Node")
class ScreeningFeedbackTests(unittest.TestCase):
    def test_t2_accepts_t4_difference_reconfirms_and_records_recheck_of_same_candidate(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manifest, initial, result = run_feedback_roundtrip(root)
            feedback, = initial["rule_feedback"]
            self.assertEqual(initial["reviews"][0]["status"], "rule_gap")
            self.assertIn("边界清楚", feedback["t2_request"]["difference"])
            received = load(root / "t2-hold.json")
            self.assertEqual(received["intake_status"], "hold_requested")
            checked, = result["reviews"]
            self.assertEqual(checked["status"], "passed")
            history, = checked["history"]
            self.assertEqual(history["status"], "rule_gap")
            self.assertEqual(history["review_binding"], initial["binding"])
            self.assertEqual(checked["candidate_id"], feedback["candidate_id"])
            self.assertEqual(checked["generation_binding"], initial["binding"])
            self.assertGreater(checked["review_binding"]["config_revision"], history["review_binding"]["config_revision"])
            final = load(root / "t2-recorded-result.json")
            self.assertEqual(final["outcome"], "rules_aligned")
            self.assertEqual(final["binding"]["run_id"], result["review_binding"]["run_id"])
            self.assertFalse(result["rule_feedback"])
            with self.assertRaisesRegex(ScreeningError, "later confirmed T2 revision"):
                screen_round(manifest, revised_rule_source=root / "initial-t2.json", previous_report=initial)


if __name__ == "__main__":
    unittest.main()
