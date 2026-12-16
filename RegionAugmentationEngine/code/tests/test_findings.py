"""Qualitative and measurable finding paths against the actual T2 workbench."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from examples.run_t2_findings import make_finding_fixture
from region_augmentation.__main__ import main
from region_augmentation.io import load_json
from region_augmentation.rules import read_t2


@unittest.skipUnless(which("node"), "the official T2 workbench requires Node")
class FindingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.root = Path(scratch.name)
        cls.bundle, cls.materials = make_finding_fixture(cls.root / "inputs")
        cls.view = read_t2(cls.bundle, consumer="T4", purpose="preflight")

    def cli(self, *args):
        stderr = StringIO()
        with redirect_stdout(StringIO()), redirect_stderr(stderr):
            code = main([str(argument) for argument in args])
        self.assertEqual(code, 0, stderr.getvalue())

    def batch(self, reference_id, budget=60):
        out = self.root / f"{reference_id}-{budget}"
        ref = next(row for row in self.view["snapshot"]["confirmed_values"]["references"] if row["id"] == reference_id)
        tendency_id, = ref["applicableTendencyIds"]
        self.cli("batch", "--t2-handoff", self.bundle, "--t2-purpose", "preflight", "--materials", self.materials,
                 "--out", out, "--batch-id", out.name, "--round-id", "initial", "--count", 1,
                 "--reference-id", reference_id, "--tendency-id", tendency_id, "--method", "mscea", "--budget", budget, "--top-k", 1)
        status = load_json(out / "status.json")
        manifest = out / status["rounds"][0]["details"]["manifest"]
        self.cli("verify", "--manifest", manifest, "--out", out / "readback.json", "--feedback-out", out / "feedback.json")
        report = load_json(out / "readback.json")
        self.assertEqual(report["feedback"]["selected"], [])
        return load_json(manifest), report, status

    def test_default_qualitative_path_changes_pixels_and_preserves_complete_rule_for_review(self):
        manifest, report, _ = self.batch("preserve")
        candidate, = manifest["candidates"]
        run, = manifest["runs"]
        assessment, = report["assessments"]
        rule, = candidate["tendency"]["rules"]
        self.assertEqual(rule["kind"], "preserve_finding")
        self.assertEqual(rule["valueAuthority"], "confirmed_tendency")
        self.assertEqual(rule["applicability"]["sourceConditions"]["original_wording"], "单张轴位 CT 合成切片左半区上标注的同一病灶。")
        self.assertIn("未见毛刺，可能分叶", candidate["tendency"]["original_text"])
        self.assertTrue(rule["review"]["sourceLanguage"]["negationPresent"])
        self.assertTrue(rule["review"]["sourceLanguage"]["uncertaintyPresent"])
        self.assertIsNone(run["interval_mm"])
        self.assertEqual(run["objective"]["maximize"], "changed_target_mask_pixels")
        self.assertGreater(candidate["changes"]["changed_target_mask_pixels"], 0)
        self.assertEqual(candidate["method"]["objective"], candidate["changes"]["changed_target_mask_pixels"])
        self.assertNotIn("candidate_diameter_mm", candidate["lesion"])
        self.assertEqual(candidate["qualification"]["independent_review"], "pending")
        self.assertEqual(candidate["qualification"]["quantitative"], "not_applicable")
        self.assertIsNone(assessment["passes_numeric_rules"])
        self.assertTrue(assessment["matches_generation_record"])
        self.assertTrue(assessment["spatial_checks_pass"])
        self.assertTrue(assessment["source_finding_observation_recorded"])
        self.assertEqual(assessment["unresolved_visual_rule_ids"], [rule["id"]])

    def test_compound_uses_bound_long_diameter_and_keeps_joint_applicability_and_batch_share(self):
        manifest, report, _ = self.batch("compound")
        candidate, = manifest["candidates"]
        assessment, = report["assessments"]
        run, = manifest["runs"]
        rules = {row["kind"]: row for row in candidate["tendency"]["rules"]}
        qualitative = rules["preserve_finding"]
        self.assertIn("仅在合成轴位 CT 切片左半区内", qualitative["originalText"])
        self.assertTrue(qualitative["review"]["preserveConjunctionAndAlternatives"])
        self.assertTrue(qualitative["review"]["sourceLanguage"]["conditionPresent"])
        self.assertTrue(qualitative["review"]["sourceLanguage"]["alternativePresent"])
        self.assertEqual(run["interval_mm"], [17.6, 19])
        self.assertFalse(run["baseline"]["measurement_satisfies_interval"])
        self.assertTrue(assessment["passes_numeric_rules"])
        self.assertEqual(assessment["unresolved_visual_rule_ids"], [qualitative["id"]])
        self.assertEqual(assessment["batch_rule_ids_for_t4"], [rules["batch_share"]["id"]])

    def test_source_absence_and_missing_observation_do_not_borrow_another_lesion(self):
        for case, label, reason in (("source-absent", 2, "absent"), ("source-unverified", 1, "unverified")):
            with self.subTest(case=case):
                manifest, report, status = self.batch(case)
                self.assertEqual(manifest["runs"], [])
                self.assertEqual(status["generated_candidate_count"], 0)
                skipped, = report["generation_skipped"]
                self.assertEqual(skipped["reasons"], [f"source_finding_{reason}"])
                observation, = skipped["source_findings"]
                self.assertEqual((observation["label"], observation["status"]), (label, reason))

    def test_only_confirmed_measurable_strengthening_seeks_a_directional_change(self):
        manifest, report, _ = self.batch("strengthen")
        run, = manifest["runs"]
        assessment, = report["assessments"]
        finding, = assessment["strengthening_measurements"]
        self.assertIsNone(run["interval_mm"])
        self.assertEqual(finding["required_minimum_delta_mm"], 0.5)
        self.assertTrue(finding["passes"])
        self.assertGreaterEqual(assessment["delta_mm"], finding["required_minimum_delta_mm"])
        self.assertTrue(assessment["spatial_checks_pass"])
        self.assertFalse(assessment["eligible_for_simulated_selection"])
        self.assertIn(finding["rule_id"], assessment["unresolved_visual_rule_ids"])
        _, blocked, status = self.batch("strengthen-unavailable")
        self.assertEqual(status["generated_candidate_count"], 0)
        skipped, = blocked["generation_skipped"]
        self.assertTrue(skipped["reasons"][0].startswith("strengthening_requires_supported_same_lesion_measurement:"))

    def test_baseline_alone_does_not_produce_a_qualitative_candidate(self):
        manifest, report, _ = self.batch("preserve", budget=1)
        run, = manifest["runs"]
        self.assertEqual(run["evaluations"], 1)
        self.assertEqual(run["reason"], "budget_without_changed_candidate")
        self.assertEqual(report["reviewed_candidate_count"], 0)
