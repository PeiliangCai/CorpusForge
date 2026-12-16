"""Exercise the T5 patient split and provenance checks through the CLI."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


CODE = Path(__file__).resolve().parents[1]
EXAMPLE = CODE / "fixtures/patient-split-example.json"
AUGMENTATIONS = CODE / "fixtures/patient-split-augmentations.json"


class PatientSplitTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.study = json.loads(EXAMPLE.read_text(encoding="utf-8"))

    def write_input(self, name, value):
        path = self.directory / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(CODE / "patient_split.py"), *map(str, args)],
            capture_output=True,
            text=True,
            check=False,
        )

    def report(self, *args):
        result = self.run_cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def assert_rejected(self, error_text, *args):
        result = self.run_cli(*args)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn(error_text, result.stderr)

    def test_original_only_report_groups_all_slices_by_patient(self):
        groups = self.report(EXAMPLE)["groups"]
        self.assertEqual(groups["train"]["counts"], {"patients": 2, "original_images": 3, "augmented_images": 0})
        self.assertEqual(groups["test"]["patient_ids"], ["demo-p04"])
        test_originals = groups["test"]["originals"]
        self.assertEqual([row["image_id"] for row in test_originals], ["demo-p04-s01", "demo-p04-s02"])
        self.assertEqual(
            groups["validation"]["counts"], {"patients": 1, "original_images": 1, "augmented_images": 0},
        )

    def test_validation_split_is_optional(self):
        self.study["assignments"] = [row for row in self.study["assignments"] if row["split"] != "validation"]
        self.study["originals"] = [row for row in self.study["originals"] if row["patient_id"] != "demo-p03"]
        groups = self.report(self.write_input("study.json", self.study))["groups"]
        self.assertEqual(
            groups["validation"]["counts"], {"patients": 0, "original_images": 0, "augmented_images": 0},
        )

    def test_augmentations_preserve_the_baseline_and_inherit_source_patients(self):
        baseline = self.report(EXAMPLE)
        digest = baseline["original_split_sha256"]
        comparison = self.report(EXAMPLE, "--augmented", AUGMENTATIONS, "--expected-original-split-sha256", digest)
        self.assertEqual(comparison["original_split_sha256"], digest)
        for split in ("validation", "test"):
            self.assertEqual(comparison["groups"][split], baseline["groups"][split])
        training = comparison["groups"]["train"]
        self.assertEqual(training["originals"], baseline["groups"]["train"]["originals"])
        self.assertEqual(training["counts"], {"patients": 2, "original_images": 3, "augmented_images": 2})
        self.assertEqual(training["augmented"], [
            {"image_id": "demo-aug-01", "source_image_id": "demo-p01-s02", "patient_id": "demo-p01"},
            {"image_id": "demo-aug-02", "source_image_id": "demo-p02-s01", "patient_id": "demo-p02"},
        ])

    def test_report_is_stable_across_reordered_input(self):
        baseline = self.report(EXAMPLE, "--augmented", AUGMENTATIONS)
        self.study["assignments"].reverse()
        self.study["originals"].reverse()
        records = json.loads(AUGMENTATIONS.read_text(encoding="utf-8"))
        records.reverse()
        reordered = self.report(
            self.write_input("study.json", self.study), "--augmented", self.write_input("aug.json", records),
        )
        self.assertEqual(reordered, baseline)

    def test_baseline_reuse_refuses_changed_original_cohort(self):
        digest = self.report(EXAMPLE)["original_split_sha256"]
        self.study["originals"].append({"image_id": "demo-p04-s03", "patient_id": "demo-p04"})
        self.assert_rejected(
            "differs from the expected baseline",
            self.write_input("study.json", self.study), "--augmented", AUGMENTATIONS,
            "--expected-original-split-sha256", digest,
        )

    def test_original_patients_must_match_the_assignment_cohort(self):
        extra_row = {"image_id": "demo-new-s01", "patient_id": "demo-unknown"}
        self.study["originals"].append(extra_row)
        self.assert_rejected("has no assignment for patient", self.write_input("study.json", self.study))
        self.study["originals"].pop()
        self.study["assignments"].append({"patient_id": "demo-unknown", "split": "test"})
        self.assert_rejected("lack original images", self.write_input("study.json", self.study))

    def test_training_and_test_require_an_original_patient(self):
        for split in ("train", "test"):
            with self.subTest(split=split):
                kept = [row for row in self.study["assignments"] if row["split"] != split]
                kept_ids = {row["patient_id"] for row in kept}
                study = {
                    "assignments": kept,
                    "originals": [row for row in self.study["originals"] if row["patient_id"] in kept_ids],
                }
                self.assert_rejected(
                    f"split {split!r} requires at least one original patient", self.write_input("study.json", study),
                )

    def test_duplicate_and_conflicting_assignments_are_rejected(self):
        for split, error in [("train", "duplicate assignment"), ("test", "is assigned to both 'train' and 'test'")]:
            with self.subTest(split=split):
                self.study["assignments"].append({"patient_id": "demo-p01", "split": split})
                self.assert_rejected(error, self.write_input("study.json", self.study))
                self.study["assignments"].pop()

    def test_conflicting_split_for_a_slice_is_rejected(self):
        self.study["originals"][1]["split"] = "test"
        self.assert_rejected(
            "conflicts with the patient split 'train'", self.write_input("study.json", self.study),
        )

    def test_source_link_is_rejected_on_an_original_record(self):
        self.study["originals"].append({
            "image_id": "added", "patient_id": "demo-p04", "source_image_id": "demo-p04-s01", "split": "test",
        })
        self.assert_rejected("unknown fields: source_image_id", self.write_input("study.json", self.study))

    def test_same_original_id_cannot_appear_twice(self):
        for patient_id in ("demo-p01", "demo-p04"):
            with self.subTest(patient_id=patient_id):
                self.study["originals"].append({"image_id": "demo-p01-s01", "patient_id": patient_id})
                self.assert_rejected("repeats original image_id", self.write_input("study.json", self.study))
                self.study["originals"].pop()

    def test_augmentation_from_or_into_a_held_out_split_is_rejected(self):
        for split, source in [("validation", "demo-p03-s01"), ("test", "demo-p04-s01")]:
            with self.subTest(split=split):
                held_out_source = [{"image_id": "added", "source_image_id": source, "split": "train"}]
                self.assert_rejected(
                    f"patient in {split!r}", EXAMPLE, "--augmented", self.write_input("aug.json", held_out_source),
                )
                held_out_target = [{"image_id": "added", "source_image_id": "demo-p01-s01", "split": split}]
                self.assert_rejected(
                    "conflicts with the patient split 'train'", EXAMPLE,
                    "--augmented", self.write_input("aug.json", held_out_target),
                )

    def test_missing_unknown_or_derived_source_is_rejected(self):
        known_augmented = {"image_id": "added", "source_image_id": "demo-p01-s01"}
        bad_sources = [
            ({"image_id": "other"}, "missing fields: source_image_id"),
            ({"image_id": "other", "source_image_id": ""}, "must be a nonempty string"),
            ({"image_id": "other", "source_image_id": "missing"}, "does not identify an original image"),
            ({"image_id": "other", "source_image_id": "other"}, "does not identify an original image"),
            ({"image_id": "other", "source_image_id": "added"}, "does not identify an original image"),
        ]
        for row, error in bad_sources:
            with self.subTest(row=row):
                self.assert_rejected(
                    error, EXAMPLE, "--augmented", self.write_input("aug.json", [known_augmented, row]),
                )

    def test_augmentation_cannot_claim_a_different_patient(self):
        records = [{"image_id": "added", "source_image_id": "demo-p01-s01", "patient_id": "demo-p02"}]
        self.assert_rejected(
            "disagrees with source patient 'demo-p01'", EXAMPLE, "--augmented", self.write_input("aug.json", records),
        )

    def test_augmented_ids_must_be_unique_across_inputs(self):
        added = {"image_id": "added", "source_image_id": "demo-p01-s01"}
        for image_id in ("added", "demo-p01-s01"):
            with self.subTest(image_id=image_id):
                records = [added, {"image_id": image_id, "source_image_id": "demo-p01-s01"}]
                self.assert_rejected("repeats image_id", EXAMPLE, "--augmented", self.write_input("aug.json", records))

    def test_duplicate_json_fields_and_null_augmentation_manifest_are_rejected(self):
        path = self.directory / "study.json"
        path.write_text('{"assignments": [], "assignments": [], "originals": []}', encoding="utf-8")
        self.assert_rejected("duplicate JSON field 'assignments'", path)
        self.assert_rejected(
            "augmented must be a JSON array", EXAMPLE, "--augmented", self.write_input("aug.json", None),
        )


if __name__ == "__main__":
    unittest.main()
