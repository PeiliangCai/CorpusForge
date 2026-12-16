"""Exercise feedback-directed generation through the T3 CLI and stored artifacts."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from examples.make_engineering_inputs import make_engineering_inputs
from region_augmentation.__main__ import main
from region_augmentation.io import InputError, file_digest, load_json, write_json
from region_augmentation.materials import load_materials
from region_augmentation.replenish import _validate_feedback
from region_augmentation.rules import load_example_rules, load_t2_rules


class ReplenishmentCliTests(unittest.TestCase):
    def setUp(self):
        temporary = Path(self.enterContext(TemporaryDirectory()))
        self.inputs = temporary / "inputs"
        self.output = temporary / "batch"
        self.feedback_path = temporary / "feedback.json"
        make_engineering_inputs(self.inputs)

    def cli(self, *args, expected=0):
        err = StringIO()
        with redirect_stdout(StringIO()), redirect_stderr(err):
            code = main([str(argument) for argument in args])
        self.assertEqual(code, expected, err.getvalue())
        return err.getvalue()

    def common(self):
        return ("--materials", self.inputs / "materials.json", "--example-rules", self.inputs / "rules.json",
                "--out", self.output, "--budget", 60)

    def start(self, reference="engine-01", tendency="example-widen"):
        self.cli("batch", *self.common(), "--batch-id", "replenishment-test", "--round-id", "first",
                 "--reference-id", reference, "--tendency-id", tendency, "--method", "mscea", "--seed", 11, "--count", 1)
        self.assertEqual(self.status()["generated_candidate_count"], 1)

    def status(self):
        return load_json(self.output / "status.json")

    def manifest_path(self):
        return self.output / self.status()["rounds"][-1]["details"]["manifest"]

    def group(self, tendency_id, reference_id, count, **extras):
        rules = load_example_rules(self.inputs / "rules.json")
        tendency_version = next(tendency.version for tendency in rules.tendencies if tendency.id == tendency_id)
        references = [reference_id] if isinstance(reference_id, str) else reference_id
        return {"tendency_id": tendency_id, "tendency_version": tendency_version, "missing_count": count,
                "reference_ids": references, **extras}

    def feedback(self, round_id, round_number, missing_count, groups=(), **extras):
        self.cli("verify", "--manifest", self.manifest_path(), "--out", self.inputs / "readback.json",
                 "--feedback-out", self.feedback_path)
        feedback = load_json(self.feedback_path)
        feedback["replenishment"] = {"round_id": round_id, "round_number": round_number, "missing_count": missing_count,
                                     "parent_manifest_sha256": file_digest(self.manifest_path()), "groups": list(groups),
                                     **extras}
        return feedback

    def submit(self, feedback, *search, expected=0):
        write_json(self.feedback_path, feedback)
        return self.cli("replenish", *self.common(), "--input", self.feedback_path, *search, expected=expected)

    def test_scope_without_material_stays_open_and_keeps_per_tendency_selection_counts(self):
        self.start()
        feedback = self.feedback("scoped-empty", 2, 3, [self.group("example-unavailable", "engine-01", 3)])
        self.assertEqual(len(feedback["selected"]), 1)
        self.submit(feedback, "--method", "mscea", "--seeds", 11)
        status = self.status()
        manifest = load_json(self.manifest_path())
        self.assertEqual(manifest["candidate_count"], 0)
        self.assertEqual(manifest["replenishment"]["result_reason"], "requested_material_unavailable")
        self.assertEqual(manifest["replenishment"]["groups"][0]["reasons"], ["source_finding_absent"])
        self.assertFalse(status["final"])
        self.assertIsNone(status["stop_reason"])
        by_tendency = {row["tendency_id"]: row for row in status["tendencies"]}
        self.assertEqual(by_tendency["example-widen"]["selected_pair_count"], 1)
        self.assertEqual(by_tendency["example-unavailable"]["selected_pair_count"], 0)
        self.assertIn("source_finding_absent", by_tendency["example-unavailable"]["zero_result_reasons"])

        recovery = self.feedback("next-scope", 3, 3, [self.group("example-widen", "engine-01", 1)],
                                 requested_candidate_count=1)
        self.submit(recovery, "--method", "mscea", "--seeds", 11)
        self.assertEqual(self.status()["stop_reason"], "awaiting_feedback")
        self.assertEqual(load_json(self.manifest_path())["candidates"][0]["material_id"], "engine-01")

    def test_real_replenish_rejects_mismatched_binding_selection_and_group_scope(self):
        self.start()
        valid = self.feedback("second", 2, 3, [self.group("example-widen", "engine-01", 1)], requested_candidate_count=1)
        initial = self.status()
        cases = [
            ("different batch", lambda row: row.update(batch_id="foreign")),
            ("different version binding", lambda row: row["binding"].update(config_revision=7)),
            ("different materials digest", lambda row: row.update(materials_digest="other")),
            ("purpose must match", lambda row: row.update(simulated_t4=False)),
            ("unknown candidate", lambda row: row["selected"][0].update(candidate_id="other-round-candidate")),
            ("latest committed round", lambda row: row.update(round_id="foreign-parent")),
            ("shortfall", lambda row: row["replenishment"].update(missing_count=0)),
            ("immediately follow", lambda row: row["replenishment"].update(round_number=3)),
            ("committed parent manifest", lambda row: row["replenishment"].update(parent_manifest_sha256="different")),
            ("bound rules", lambda row: row["replenishment"]["groups"][0].update(tendency_version="different")),
            ("outside the bound materials", lambda row: row["replenishment"]["groups"][0].update(reference_ids=["foreign"])),
        ]
        for message, edit in cases:
            with self.subTest(message=message):
                invalid = deepcopy(valid)
                edit(invalid)
                self.assertIn(message, self.submit(invalid, expected=2))
                self.assertEqual(self.status(), initial)
        directive = valid["replenishment"]
        del directive["requested_candidate_count"]
        del directive["groups"][0]["missing_count"]
        directive["groups"][0]["requested_candidate_count"] = 4
        self.submit(valid, "--method", "mscea", "--seeds", 11)
        request = load_json(self.manifest_path())["replenishment"]
        self.assertEqual((request["missing_count"], request["requested_candidate_count"]), (3, 4))
        self.assertNotIn("missing_count", request["groups"][0])
        changed = deepcopy(valid)
        changed["replenishment"]["round_id"] = "other-successor"
        self.assertIn("latest committed round", self.submit(changed, "--method", "mscea", "--seeds", 11, expected=2))
        self.assertIn("different request", self.submit(valid, "--method", "mscea", "--seeds", 23, expected=2))

    def test_duplicate_source_content_across_methods_seeds_and_material_alias(self):
        rules_path = self.inputs / "rules.json"
        rules = load_json(rules_path)
        rules["tendencies"][0]["interval_mm"] = [1, 100]
        write_json(rules_path, rules)
        slice_path = self.inputs / "engine-01.npz"
        with np.load(slice_path, allow_pickle=False) as source:
            data = {key: source[key] for key in source.files}
        data["allowed_mask"] = np.zeros_like(data["image"], dtype=bool)
        np.savez_compressed(slice_path, **data)
        materials_path = self.inputs / "materials.json"
        materials = load_json(materials_path)
        materials["materials"].append({**materials["materials"][0], "id": "same-original"})
        write_json(materials_path, materials)
        self.start("engine-02", "example-preserve-size")
        group = self.group("example-widen", ["same-original", "engine-01"], 2)
        feedback = self.feedback("second", 2, 4, [group], requested_candidate_count=2)
        feedback["selected"] = []
        self.submit(feedback, "--methods", "mhoa", "hybrid", "--seeds", 11, 23)
        manifest = load_json(self.manifest_path())
        self.assertEqual(manifest["candidate_count"], 1)
        self.assertEqual(manifest["candidates"][0]["material_id"], "same-original")
        self.assertTrue(manifest["candidates"][0]["unchanged"])
        self.assertEqual(len(manifest["runs"]), 8)
        self.assertEqual({run["reason"] for run in manifest["runs"][1:]}, {"only_duplicate_candidates_returned"})
        self.assertEqual(manifest["replenishment"]["function_evaluations"], 8 * 60)
        repeat = self.feedback("third", 3, 4, [group], requested_candidate_count=1)
        repeat["selected"] = [{"candidate_id": manifest["candidates"][0]["candidate_id"], "pair_id": "invalid"}]
        self.assertIn("unchanged candidate", self.submit(repeat, expected=2))

    def test_formal_feedback_requires_the_external_t4_origin(self):
        context = {"engineering_only": False}
        rules = load_example_rules(self.inputs / "rules.json")
        materials, _ = load_materials(self.inputs / "materials.json")
        valid = {"schema_version": "t3-t4-feedback-1", "simulated_t4": False,
                 "source": {"producer": "T4", "review_record_ref": "contract-test-review"}, "replenishment": {}}
        self.assertEqual(_validate_feedback(valid, context, rules, materials), {})
        for invalid in ({**valid, "simulated_t4": True}, {**valid, "simulation_note": "readback simulation"},
                        {**valid, "source": {"producer": "T4 simulation", "review_record_ref": "readback.json"}},
                        {**valid, "source": {"producer": "T4"}}):
            with self.subTest(invalid=invalid), self.assertRaises(InputError):
                _validate_feedback(invalid, context, rules, materials)

    @unittest.skipUnless(which("node"), "the official T2 reader requires Node")
    def test_official_t2_reference_applicability_limits_group_selection(self):
        bundle = Path(__file__).resolve().parents[1] / "evidence/engineering-2026-11-24/t2/preflight-bundle.json"
        rules = load_t2_rules(bundle, purpose="preflight")
        context = {"engineering_only": True}
        materials, _ = load_materials(self.inputs / "materials.json")
        tendency = rules.tendencies[0]
        feedback = {"schema_version": "t3-t4-feedback-1", "simulated_t4": True, "replenishment": {"groups": [
            {"tendency_id": tendency.id, "tendency_version": tendency.version, "missing_count": 1,
             "reference_ids": ["engine-01"]}]}}
        with self.assertRaisesRegex(InputError, "T2 applicability"):
            _validate_feedback(feedback, context, rules, materials)
        group = feedback["replenishment"]["groups"][0]
        group["reference_ids"] = sorted(tendency.references)
        self.assertTrue(group["reference_ids"])
        self.assertEqual(_validate_feedback(feedback, context, rules, materials), feedback["replenishment"])


if __name__ == "__main__":
    unittest.main()
