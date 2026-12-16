"""Test the input adapter, CLI and candidate handoff end to end."""

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from examples.make_engineering_inputs import make_engineering_inputs
from region_augmentation.__main__ import main
from region_augmentation.io import InputError, file_digest, load_json, write_json
from region_augmentation.ledger import BatchLedger
from region_augmentation.materials import load_materials
from region_augmentation.rules import load_example_rules, load_t2_rules, read_t2
from region_augmentation.verify import verify_handoff


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        sandbox = TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.cwd = Path(sandbox.name)
        self.inputs = self.cwd / "inputs"
        self.output = self.cwd / "output"
        make_engineering_inputs(self.inputs)

    def cli(self, *args, expected=0):
        err = StringIO()
        with redirect_stdout(StringIO()), redirect_stderr(err):
            code = main([str(argument) for argument in args])
        self.assertEqual(code, expected, err.getvalue())
        return err.getvalue()

    def generation_options(self):
        return ("--materials", self.inputs / "materials.json", "--example-rules", self.inputs / "rules.json", "--out", self.output)

    def test_equal_budget_and_independent_measurement_from_stored_candidates(self):
        self.cli("compare", *self.generation_options(), "--reference-id", "engine-01", "--tendency-id", "example-widen",
                 "--seeds", 11, 23, "--budget", 60, "--population", 10)
        path = self.output / "manifest.json"
        manifest = load_json(path)
        self.assertEqual(manifest["purpose"], "independent_method_comparison")
        self.assertFalse(manifest["trial_settings"]["uses_batch_candidate_quota"])
        self.assertEqual(len(manifest["runs"]), 6)
        self.assertTrue(all(run["evaluations"] == 60 for run in manifest["runs"]))
        self.assertTrue(all(not run["baseline"]["measurement_satisfies_interval"] for run in manifest["runs"]))
        self.assertEqual({tuple(run["initial_microscale_radius_rc"]) for run in manifest["runs"] if run["method"] != "mhoa"}, {(1, 1)})
        readback = verify_handoff(path)
        self.assertEqual(readback["reviewed_candidate_count"], manifest["candidate_count"])
        self.assertGreater(readback["reviewed_candidate_count"], 0)
        for assessment in readback["assessments"]:
            self.assertTrue(assessment["matches_generation_record"])
            self.assertTrue(assessment["passes_numeric_rules"])
            self.assertTrue(assessment["spatial_checks_pass"])
            self.assertTrue(assessment["region_masks_match_independent_reconstruction"])
            self.assertEqual(assessment["other_lesion_label_mismatch_pixels"], 0)
        changed = manifest["candidates"][0]
        (self.output / changed["candidate"]["slice"]["path"]).write_bytes(b"changed")
        self.assertRaisesRegex(InputError, "changed handoff artifact", verify_handoff, path)

    def test_missing_slice_scale_fails_and_absent_finding_skips(self):
        self.cli("single", *self.generation_options(), "--reference-id", "engine-03", "--tendency-id", "example-widen")
        manifest = load_json(self.output / "manifest.json")
        self.assertEqual(manifest["skipped"][0]["reasons"], ["source_lesion_missing"])
        self.assertEqual(manifest["candidate_count"], 0)
        self.cli("single", *self.generation_options(), "--reference-id", "engine-01", "--tendency-id", "example-unavailable")
        manifest = load_json(self.output / "manifest.json")
        self.assertEqual(manifest["skipped"][0]["reasons"], ["source_finding_absent"])
        self.assertEqual(manifest["runs"], [])
        np.savez(self.inputs / "engine-03.npz", image=np.ones((8, 8)), lesion_labels=np.zeros((8, 8), dtype=np.uint8))
        self.assertRaisesRegex(InputError, "spacing_mm", load_materials, self.inputs / "materials.json")

    @unittest.skipUnless(which("node"), "the official T2 reader requires Node")
    def test_t2_uses_the_official_reader_and_preserves_the_full_statement(self):
        fixture = (Path(__file__).resolve().parents[1] / "evidence/engineering-2026-11-24/t2/preflight-bundle.json")
        rules = load_t2_rules(fixture, purpose="preflight")
        t4 = read_t2(fixture, consumer="T4", purpose="preflight", expected_binding=rules.binding)
        self.assertTrue(rules.engineering_only)
        self.assertFalse(t4["generationReady"])
        tendency = rules.tendencies[0]
        self.assertEqual(tendency.source["originalText"], "本合成病例的同一病灶呈椭圆形，边界清楚。")
        self.assertEqual(tendency.interval_mm, (17.6, 19.0))
        self.assertEqual(len(tendency.review_rule_ids), 1)
        self.assertRaisesRegex(InputError, "reader refused dispatch", read_t2, fixture, purpose="dispatch")
        self.assertRaisesRegex(InputError, "different|differs", read_t2, fixture, purpose="preflight",
                               expected_binding={"config_revision": 0})
        modified = load_json(fixture)
        modified["artifacts"]["rules"][-1]["adoptedText"] = "modified"
        tampered = self.cwd / "tampered.json"
        write_json(tampered, modified)
        self.assertRaisesRegex(InputError, "reader refused preflight", load_t2_rules, tampered, purpose="preflight")

    def test_unchanged_candidate_counts_as_one_and_cannot_be_a_simulated_new_pair(self):
        rules_path = self.inputs / "rules.json"
        rules = load_json(rules_path)
        rules["tendencies"][0]["interval_mm"] = [1, 100]
        write_json(rules_path, rules)
        slice_path = self.inputs / "engine-01.npz"
        with np.load(slice_path, allow_pickle=False) as source:
            data = {key: source[key] for key in source.files}
        data["allowed_mask"] = np.zeros_like(data["image"], dtype=bool)
        np.savez(slice_path, **data)
        generate = ("batch", *self.generation_options(), "--reference-id", "engine-01", "--tendency-id", "example-widen",
                    "--batch-id", "identity-check", "--round-id", "initial", "--count", 1, "--budget", 5)
        self.cli(*generate)
        summary = load_json(self.output / "status.json")
        self.assertEqual(summary["generated_candidate_count"], 1)
        self.assertEqual(summary["unchanged_candidate_count"], 1)
        self.assertEqual(summary["changed_candidate_count"], 0)
        self.assertEqual(summary["stop_reason"], "awaiting_feedback")
        self.assertFalse(summary["final"])
        self.cli(*generate)
        self.assertEqual(load_json(self.output / "status.json"), summary)
        path = self.output / summary["rounds"][0]["details"]["manifest"]
        candidate = load_json(path)["candidates"][0]
        self.assertEqual(candidate["counts"], {"candidates": 1, "changed_candidates": 0})
        review = verify_handoff(path, include_feedback=True)
        self.assertEqual(review["feedback"]["selected"], [])
        self.assertTrue(review["assessments"][0]["unchanged_image"])

    def test_feedback_mode_agrees_with_persisted_contract_context(self):
        # Both ledgers below contain contract fixtures, independent of any clinical dispatch.
        for engineering in (True, False):
            with self.subTest(engineering=engineering):
                place = self.cwd / f"feedback-contract-{engineering}"
                context = {"batch_id": "fixture", "engineering_only": engineering, "binding": {"rules_version": "contract-test"},
                           "target_count": 1, "candidate_limit": 2, "materials_digest": "fixture-only", "tendency_ids": ["t-1"]}
                write_json(place / "batch-context.json", context)
                fixture = place / "fixture.json"
                write_json(fixture, {"purpose": "feedback contract test"})
                ledger = BatchLedger(place / "ledger.sqlite", context=context)
                ledger.run_round("r-1", request={}, requested_count=1, generate=lambda _: {
                    "candidates": [{"candidate_id": "c-1", "tendency_id": "t-1", "unchanged": False}],
                    "material_available": True, "details": {"manifest": fixture.name, "manifest_sha256": file_digest(fixture),
                                                             "tendencies": []},
                })
                record = {"schema_version": "t3-t4-feedback-1", "batch_id": "fixture", "round_id": "r-1",
                          "binding": context["binding"], "simulated_t4": not engineering,
                          "selected": [{"candidate_id": "c-1", "pair_id": "pair-1"}]}
                record_path = place / "feedback.json"
                arguments = ("feedback", "--round-id", "r-1", "--input", record_path, "--out", place)
                write_json(record_path, record)
                self.assertIn("purpose", self.cli(*arguments, expected=2))
                record["simulated_t4"] = engineering
                if not engineering:
                    write_json(record_path, record)
                    self.assertIn("external T4", self.cli(*arguments, expected=2))
                    record["source"] = {"producer": "T4", "review_record_ref": "contract-test-review"}
                write_json(record_path, record)
                self.cli(*arguments)
                round_row = load_json(place / "status.json")["rounds"][0]
                self.assertEqual(round_row["selected_count"], 1)
                self.assertIs(round_row["feedback_simulated"], engineering)
                self.assertEqual(round_row["feedback_source"], record.get("source"))

    def test_formal_dispatch_cannot_bypass_the_batch_quota_using_a_trial(self):
        rule_set = load_example_rules(self.inputs / "rules.json")
        dispatch_contract = replace(rule_set, engineering_only=False, purpose="dispatch", candidate_limit=0)
        with patch("region_augmentation.__main__._rules", return_value=dispatch_contract):
            for command in ("single", "compare"):
                self.assertIn("must use batch", self.cli(command, *self.generation_options(), expected=2))
        self.assertFalse((self.output / "manifest.json").exists())


if __name__ == "__main__":
    unittest.main()
