"""Exercise zero-return cohort evidence and archive replay through the entry point."""

from contextlib import redirect_stdout
from io import StringIO
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from examples.msd_colon_cohort_results import compare_repetitions
from examples.run_msd_colon_cohort import SETTINGS, run_cohort
from region_augmentation.io import file_digest, load_json, write_json


class CohortResultsTests(unittest.TestCase):
    def test_zero_return_case_and_reused_challenge_have_one_budget_and_replay(self):
        with TemporaryDirectory() as directory, redirect_stdout(StringIO()):
            root = Path(directory)
            source = self._write_reused_challenge(root)
            first, replay = root / "first", root / "replay"
            summary = run_cohort(source, first)
            run_cohort(source, replay)

            self.assertEqual(summary["audit_status"], "passed")
            self.assertTrue(summary["protection_challenge"]["included_in_primary"])
            self.assertEqual(list(summary["cases"]), ["colon_fixture"])
            totals = summary["primary_totals"]
            self.assertEqual(totals["function_evaluations"], 540)
            self.assertEqual(totals["returned_candidates"], 0)
            self.assertEqual(totals["runs_with_returns"], {"numerator": 0, "denominator": 9})
            self.assertEqual(totals["zero_result_runs_by_reason"], {"budget_without_feasible_candidate": 9})
            checks = totals["independent_candidate_checks"]
            self.assertIsNone(checks["complete_tendency_compliance_rate"])
            self.assertIsNone(checks["protected_image"]["maximum_changed_pixels_per_candidate"])
            case = summary["cases"]["colon_fixture"]
            self.assertEqual(case["protected_pixels_in_target_margin_before_exclusion"], 16)
            audit = load_json(first / case["audit"])
            self.assertTrue(all(identity is None for identity in audit["preview"]["candidate_ids"].values()))
            self.assertTrue(compare_repetitions(first, replay, summary["cases"])["matches"])

            (replay / case["comparison_image"]).write_bytes(b"changed preview")
            comparison = compare_repetitions(first, replay, summary["cases"])
            self.assertFalse(comparison["matches"])
            self.assertIn("comparison.png", comparison["cases"]["colon_fixture"]["mismatched_archived_files"])

    def _write_reused_challenge(self, root):
        key = "colon_fixture"
        relative = Path("cases") / key / "input"
        inputs = root / relative
        inputs.mkdir(parents=True)
        labels = np.zeros((512, 512), dtype=np.uint8)
        labels[30:36, 30:36] = 1
        labels[30:34, 38:42] = 2
        # The geometry remains valid, but fixed controls leave no interval-feasible proposals.
        image = np.zeros(labels.shape, dtype=np.float32)
        np.savez(inputs / "slice.npz", image=image, lesion_labels=labels, spacing_mm=[1.0, 1.0],
                 allowed_mask=np.zeros(labels.shape, dtype=bool))
        diameter = math.hypot(5, 5)
        interval = [diameter + increment for increment in (0.5, 2.0)]
        source = {
            "case_id": key, "training_entry_zero_based_index": 1, "license": "test", "license_url": "test",
            "citation": "test", "official_registry": "test",
            "slice": {"axial_index_zero_based": 4, "target_label": 1, "protected_labels": [2],
                      "component_sizes_in_label_order": [36, 16], "annotated_pixels": 52, "annotated_area_mm2": 52.0,
                      "sha256": file_digest(inputs / "slice.npz"), "display_rck_to_ras_mm": np.eye(4).tolist()},
            "baseline_measurement": {"diameter_mm": diameter},
            "prespecified_comparison": {**SETTINGS, "closed_interval_mm": interval},
        }
        write_json(inputs / "source.json", source)
        write_json(inputs / "materials.json", {
            "schema_version": "t3-materials-1", "materials": [{
                "id": key, "slice": "slice.npz", "material_kind": "annotated_axial_ct", "scope": "single_axial_slice",
                "modality": "CT", "provenance": "source.json", "lesions": [
                    {"id": "target", "label": 1, "findings": {"size": {"status": "present", "basis": "fixture"}}},
                    {"id": "protected", "label": 2, "findings": {}},
                ],
            }],
        })
        write_json(inputs / "rules.json", {
            "schema_version": "t3-example-rules-1", "task_id": "zero-return", "target_count": 1, "candidate_limit": 9,
            "tendencies": [{"id": "size", "interval_mm": interval, "original_text": "Fixture interval",
                            "source": {"kind": "engineering_example", "reference": "fixture"}}],
        })
        path = root / "cohort.json"
        write_json(path, {
            "schema_version": "t3-msd-colon-cohort-inputs-1", "primary_case_keys": [key],
            "cases": {key: {"input_dir": str(relative), "case_id": key, "training_entry_zero_based_index": 1,
                            "axial_index_zero_based": 4, "baseline_diameter_mm": diameter, "closed_interval_mm": interval,
                            "annotated_pixels": 52, "annotated_area_mm2": 52.0, "component_sizes_in_label_order": [36, 16],
                            "spacing_mm_rc": [1.0, 1.0]}},
            "protection_challenge": {"status": "selected", "case_key": key, "reuses_primary_slice": True, "input_dir": str(relative)},
        })
        return path


if __name__ == "__main__":
    unittest.main()
