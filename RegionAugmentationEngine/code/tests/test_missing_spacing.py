"""Separate an absent physical scale from a damaged scale and pixel-only warping."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from examples.make_engineering_inputs import make_engineering_inputs
from examples.run_t2_findings import make_finding_fixture
from region_augmentation.__main__ import main
from region_augmentation.io import InputError, load_json, write_json
from region_augmentation.materials import load_materials
from region_augmentation.pipeline import SPACING_NEXT_ACTION
from region_augmentation.rules import read_t2


def _rewrite_spacing(original, replacement, value=None):
    with np.load(original, allow_pickle=False) as data:
        arrays = {key: data[key] for key in data.files if key != "spacing_mm"}
    if value is not None:
        arrays["spacing_mm"] = np.array(value)
    np.savez_compressed(replacement, **arrays)


class MissingSpacingTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def cli(self, *args, expected=0):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main([str(argument) for argument in args])
        self.assertEqual(code, expected, err.getvalue())
        return out.getvalue().strip(), err.getvalue()

    def test_numeric_batch_continues_with_the_calibrated_material(self):
        inputs = self.root / "engineering"
        make_engineering_inputs(inputs)
        path = inputs / "materials.json"
        materials = load_json(path)
        scaled = materials["materials"][0]
        unscaled = deepcopy(scaled)
        unscaled.update({"id": "no-spacing", "slice": "no-spacing.npz"})
        _rewrite_spacing(inputs / scaled["slice"], inputs / unscaled["slice"])
        materials["materials"] = [scaled, unscaled]
        write_json(path, materials)
        self.assertRaisesRegex(InputError, "spacing_mm", load_materials, path)
        manifest_path, _ = self.cli("batch", "--materials", path, "--example-rules", inputs / "rules.json",
                                    "--tendency-id", "example-widen", "--out", self.root / "batch", "--batch-id", "mixed",
                                    "--round-id", "initial", "--count", 2, "--method", "mscea", "--top-k", 1)
        manifest = load_json(manifest_path)
        candidate, = manifest["candidates"]
        self.assertEqual(candidate["material_id"], scaled["id"])
        self.cli("verify", "--manifest", manifest_path, "--out", self.root / "readback.json")
        checked = load_json(self.root / "readback.json")
        skipped, = checked["generation_skipped"]
        self.assertEqual(skipped["reasons"], ["source_spacing_missing"])
        self.assertEqual(skipped["next_action"], SPACING_NEXT_ACTION)
        self.assertTrue(checked["assessments"][0]["passes_numeric_rules"])

    @unittest.skipUnless(which("node"), "the official T2 workbench requires Node")
    def test_pixel_only_variant_and_capability_readback_keep_scale_unknown(self):
        bundle, path = make_finding_fixture(self.root / "t2-inputs", bind_slice_digest=False)
        materials = load_json(path)
        unscaled = path.parent / "no-spacing.npz"
        _rewrite_spacing(path.parent / "fixture-slice.npz", unscaled)
        for row in materials["materials"]:
            if row["id"] in ("preserve", "compound"):
                row["slice"] = unscaled.name
        write_json(path, materials)
        view = read_t2(bundle, purpose="preflight")
        references = {ref["id"]: ref for ref in view["snapshot"]["confirmed_values"]["references"]}
        common = ("--t2-handoff", bundle, "--t2-purpose", "preflight", "--materials", path, "--method", "mscea")
        manifest_path, _ = self.cli("single", *common, "--reference-id", "preserve", "--tendency-id",
                                    references["preserve"]["applicableTendencyIds"][0], "--out", self.root / "pure", "--top-k", 1)
        manifest = load_json(manifest_path)
        candidate, = manifest["candidates"]
        self.assertIsNone(candidate["lesion"]["spacing_mm"])
        self.assertNotIn("candidate_diameter_mm", candidate["lesion"])
        self.assertNotIn("candidate_area_mm2", candidate["lesion"])
        self.assertNotIn("long_diameter_delta_mm", candidate["changes"])
        self.assertGreater(candidate["changes"]["changed_target_mask_pixels"], 0)
        with np.load(Path(manifest_path).parent / candidate["candidate"]["slice"]["path"], allow_pickle=False) as arrays:
            self.assertNotIn("spacing_mm", arrays.files)
        self.cli("verify", "--manifest", manifest_path, "--out", self.root / "qualitative-readback.json")
        assessment, = load_json(self.root / "qualitative-readback.json")["assessments"]
        self.assertIsNone(assessment["passes_numeric_rules"])
        self.assertEqual(assessment["physical_pixel_spacing_status"], "missing")
        self.assertTrue(assessment["spatial_checks_pass"])
        numeric_trial, _ = self.cli("single", *common, "--reference-id", "compound", "--tendency-id",
                                    references["compound"]["applicableTendencyIds"][0], "--out", self.root / "numeric")
        rejected = load_json(numeric_trial)
        self.assertEqual(rejected["candidate_count"], 0)
        self.assertEqual(rejected["skipped"][0]["reasons"], ["source_spacing_missing"])
        report_path, _ = self.cli("capability", *common, "--out", self.root / "capability")
        rows = {case["reference_id"]: case for case in load_json(report_path)["cases"]}
        self.assertIsNone(rows["preserve"]["material"]["pixel_spacing_mm"])
        self.assertEqual(rows["preserve"]["status"], "candidate_pending_independent_review")
        self.assertEqual(rows["compound"]["status"], "unavailable")
        self.assertEqual(rows["compound"]["reasons"], ["source_spacing_missing"])
        self.assertEqual(rows["compound"]["next_action"], SPACING_NEXT_ACTION)

    def test_invalid_scale_stays_an_input_error(self):
        make_engineering_inputs(self.root)
        path = self.root / "materials.json"
        for scale in ([-1, 0.5], [np.nan, 0.5]):
            with self.subTest(scale=scale):
                _rewrite_spacing(self.root / "engine-01.npz", self.root / "engine-01.npz", scale)
                self.assertRaisesRegex(InputError, "finite positive", load_materials, path, allow_missing_spacing=True)
