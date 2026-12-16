"""Check the fixed slice selection and the archived MSD cohort input contract."""

from hashlib import sha256
from importlib.util import find_spec
import json
from pathlib import Path
import unittest

import numpy as np
from scipy import ndimage

from examples.audit_msd_colon import measure_diameter
from region_augmentation.materials import load_materials, match
from region_augmentation.rules import load_example_rules


COHORT_ROOT = Path(__file__).resolve().parents[1] / "evidence" / "msd-colon-cohort"


class CohortInputTests(unittest.TestCase):
    def setUp(self):
        self.cohort = json.loads((COHORT_ROOT / "cohort.json").read_bytes())

    def material_and_rule(self, row):
        path = COHORT_ROOT / row["input_dir"]
        (material,), _ = load_materials(path / "materials.json")
        rules = load_example_rules(path / "rules.json")
        self.assertEqual(material.id, row["material_id"])
        for name, digest in row["input_sha256"].items():
            self.assertEqual(sha256((path / name).read_bytes()).hexdigest(), digest)
        self.assertEqual(material.provenance["slice"]["sha256"], material.data.sha256)
        return material, rules

    def test_primary_and_protection_inputs_bind_exactly_one_target(self):
        keys = self.cohort["primary_case_keys"]
        self.assertEqual(keys, ["colon_207", "colon_215", "colon_194", "colon_098", "colon_086"])
        cases = self.cohort["cases"]
        self.assertEqual([cases[key]["axial_index_zero_based"] for key in keys], [36, 43, 61, 28, 67])
        challenge = self.cohort["protection_challenge"]
        self.assertEqual(challenge["case_key"], "colon_207-protection")
        self.assertFalse(challenge["reuses_primary_slice"])
        self.assertEqual(challenge["axial_index_zero_based"], 39)
        self.assertEqual(cases[challenge["case_key"]]["component_sizes_in_label_order"], [1780, 58])
        self.assertEqual(set(cases), {*keys, challenge["case_key"]})

        for key, row in cases.items():
            with self.subTest(case=key):
                material, rules = self.material_and_rule(row)
                tendency, = rules.tendencies
                target, reasons = match(material, tendency, rules)
                self.assertEqual(reasons, [])
                self.assertEqual(target.label, 1)
                data = material.data
                components, count = ndimage.label(data.labels != 0, structure=np.ones((3, 3)))
                self.assertEqual(count, len(material.lesions))
                sizes = np.bincount(data.labels.ravel())[1:].tolist()
                self.assertEqual(sizes, row["component_sizes_in_label_order"])
                self.assertEqual(sizes[0], max(sizes))
                for lesion in material.lesions:
                    self.assertEqual(len(np.unique(components[data.labels == lesion.label])), 1)
                if count > 1:
                    np.testing.assert_array_equal(data.protected, data.labels > 1)
                    self.assertEqual(material.lesions[1].findings[tendency.id]["status"], "unverified")
                affine = np.array(material.provenance["slice"]["display_rck_to_ras_mm"])
                np.testing.assert_array_equal(np.linalg.norm(affine[:3, :2], axis=0), data.spacing_mm)
                diameter, _, _ = measure_diameter(data.labels == 1, affine[:3, :2])
                self.assertAlmostEqual(row["baseline_diameter_mm"], diameter, places=9)
                self.assertEqual(row["closed_interval_mm"], [row["baseline_diameter_mm"] + delta for delta in (0.5, 2.0)])
                self.assertEqual(material.provenance["prespecified_comparison"]["closed_interval_mm"], row["closed_interval_mm"])

    def test_unannotated_control_binds_same_volume_and_has_no_matching_lesion(self):
        row = self.cohort["control"]
        primary = self.cohort["cases"][row["reference_primary_case_key"]]
        control, rules = self.material_and_rule(row)
        positive, _ = self.material_and_rule(primary)
        self.assertEqual(row["axial_index_zero_based"], 43)
        self.assertEqual(control.provenance["archive"], positive.provenance["archive"])
        self.assertEqual(control.data.spacing_mm, positive.data.spacing_mm)
        self.assertEqual(np.count_nonzero(control.data.labels), 0)
        self.assertFalse(control.lesions)
        tendency, = rules.tendencies
        self.assertEqual(match(control, tendency, rules), (None, ["source_lesion_missing"]))

    @unittest.skipUnless(find_spec("nibabel"), "nibabel is optional for preparing MSD volumes")
    def test_axial_selection_ties_and_component_ties(self):
        import nibabel as nib

        from examples.prepare_msd_colon import _primary_index, _slice_at
        from examples.prepare_msd_colon_cohort import _nearest_unannotated, _scan_challenge

        data = np.zeros((20, 24, 5), dtype=np.int16)
        for index in (1, 3):
            data[1:5, 1:5, index] = 1
            data[12:16, 14:18, index] = 1
        data[4:11, 4:11, 2] = 1
        counts = np.count_nonzero(data, axis=(0, 1))
        self.assertEqual(_primary_index(counts), 2)
        self.assertEqual(_primary_index(np.array([0, 49, 49])), 1)
        self.assertEqual(_nearest_unannotated(counts, 2), (0, [0, 4]))
        selected, eligible = _scan_challenge([], "test", 1, {}, data, counts)
        self.assertEqual((selected, eligible), (1, [1, 3]))
        volume = nib.Nifti1Image(data, np.eye(4))
        _, labels, _, _, sizes = _slice_at(volume, data, counts, selected)
        self.assertEqual(sizes, [16, 16])
        self.assertLess(np.flatnonzero(labels == 1)[0], np.flatnonzero(labels == 2)[0])


if __name__ == "__main__":
    unittest.main()
