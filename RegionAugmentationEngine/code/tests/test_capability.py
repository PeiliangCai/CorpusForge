"""Exercise the T2 capability probe, scope separation and evidence bindings."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from shutil import which
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from examples.run_t2_findings import CODE, make_finding_fixture
from region_augmentation.__main__ import main
from region_augmentation.io import file_digest, load_json, write_json
from region_augmentation.rules import read_t2


@unittest.skipUnless(which("node"), "the official T2 workbench requires Node")
class CapabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.root = Path(scratch.name)
        cls.preflight, cls.materials = make_finding_fixture(cls.root / "preflight")
        cls.review, cls.review_materials = make_finding_fixture(cls.root / "review", "review")

    def cli(self, *args, expected=0):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main([str(argument) for argument in args])
        self.assertEqual(code, expected, err.getvalue())
        return out.getvalue().strip(), err.getvalue()

    def probe(self, *args, name=None, expected=0, handoff=None, materials=None, purpose="preflight"):
        output = self.root / (name or self._testMethodName)
        path, error = self.cli("capability", "--t2-handoff", handoff or self.preflight, "--t2-purpose", purpose,
                               "--materials", materials or self.materials, "--out", output, *args, expected=expected)
        return (Path(path), load_json(path)) if not expected else error

    def test_preflight_probe_reports_real_bounds_numeric_and_pending_visual_outcomes(self):
        path, report = self.probe()
        same_path, _ = self.probe()
        self.assertEqual(path, same_path)
        self.assertEqual(path.with_suffix(".sha256").read_text().strip(), f"{file_digest(path)}  {path.name}")
        self.assertEqual(report["binding"], read_t2(self.preflight, purpose="preflight")["binding"])
        self.assertFalse(report["dispatch_authorized"])
        self.assertFalse(report["counts_toward_candidate_limit"])
        self.assertEqual(report["t2_handoff"]["capability_status"], "pending")
        self.assertFalse((path.parent / "ledger.sqlite").exists())
        rows = {row["reference_id"]: row for row in report["cases"]}
        self.assertEqual(rows["preserve"]["status"], "candidate_pending_independent_review")
        self.assertEqual(rows["source-absent"]["reasons"], ["source_finding_absent"])
        self.assertEqual(rows["source-unverified"]["reasons"], ["source_finding_unverified"])
        row = rows["strengthen"]
        self.assertEqual(row["status"], "numeric_candidate_found")
        self.assertTrue(row["independent_finding_review_pending"])
        self.assertTrue(row["trial"]["source_diameter_matches_generation"])
        assessment, = row["trial"]["independent_readback"]
        self.assertTrue(assessment["passes_numeric_rules"])
        self.assertTrue(assessment["spatial_checks_pass"])
        self.assertEqual(row["trial"]["evaluations"], 12)
        variable = row["decision_variable"]
        controls = [coord for point in variable["controls_rc"] for coord in point]
        measures = variable["parameters"]
        self.assertEqual(len(controls), measures["deformationCoordinateCount"])
        self.assertTrue(all(lower <= actual <= upper and actual - lower <= 3 and upper - actual <= 3
                            for lower, actual, upper in zip(measures["deformationLower"], controls, measures["deformationUpper"], strict=True)))
        subprocess.run(["node", str(CODE / "examples/check_t2_capability.mjs"), str(path), str(self.preflight), str(self.materials)],
                       check=True, capture_output=True, text=True)

    def test_small_budget_failure_is_not_a_material_failure(self):
        _, report = self.probe("--reference-id", "compound", "--budget", 1)
        compound = next(row for row in report["cases"] if row["source_lesion"] is not None)
        self.assertEqual(compound["status"], "no_feasible_candidate_within_budget")
        self.assertEqual(compound["trial"]["evaluations"], 1)
        self.assertEqual(compound["trial"]["independent_readback"], [])
        self.assertEqual(compound["trial"]["source_diameter_mm"], 16.5)
        self.assertIsNotNone(compound["decision_variable"])

    def test_material_digest_mismatch_and_missing_reference_are_explicit(self):
        place = self.root / "replacement"
        manifest = load_json(self.materials)
        with np.load(self.materials.parent / "fixture-slice.npz", allow_pickle=False) as data:
            arrays = {key: data[key] for key in data.files}
        arrays["image"][0, 0] += 1
        material = next(row for row in manifest["materials"] if row["id"] == "preserve")
        manifest["materials"] = [material]
        replacement = place / "materials.json"
        write_json(replacement, manifest)
        np.savez_compressed(place / material["slice"], **arrays)
        _, report = self.probe(materials=replacement)
        rows = {row["reference_id"]: row for row in report["cases"]}
        self.assertEqual(rows["preserve"]["reasons"], ["t2_material_content_mismatch"])
        self.assertEqual(rows["compound"]["reasons"], ["material_unavailable"])
        self.assertIsNone(rows["preserve"]["trial"])
        self.assertNotEqual(rows["preserve"]["t2_reference"]["npzSha256"], rows["preserve"]["material"]["slice_sha256"])

    def test_official_review_is_supported_only_as_a_probe_and_rejects_wrong_binding(self):
        _, report = self.probe(handoff=self.review, materials=self.review_materials, purpose="review")
        self.assertEqual(report["t2_handoff"]["purpose"], "review")
        self.assertTrue(report["engineering_only"])
        self.assertFalse(report["t2_handoff"]["generation_ready"])
        old_binding = self.root / "wrong-binding.json"
        write_json(old_binding, read_t2(self.preflight, purpose="preflight")["binding"])
        mismatch = self.probe("--expected-binding", old_binding, handoff=self.review, materials=self.review_materials,
                              purpose="review", expected=2)
        self.assertIn("version binding", mismatch)
        _, rejected = self.cli("single", "--t2-handoff", self.review, "--t2-purpose", "preflight",
                               "--materials", self.review_materials, "--out", self.root / "trial", expected=2)
        self.assertIn("refused preflight", rejected)

    def test_unregistered_rule_in_validated_view_is_reported_without_probing(self):
        view = read_t2(self.preflight, purpose="preflight")
        ref = next(row for row in view["snapshot"]["confirmed_values"]["references"] if row["id"] == "preserve")
        tendency_id, = ref["applicableTendencyIds"]
        rule = next(row for row in view["rules"] if row.get("tendencyId") == tendency_id)
        # Exercise the adapter's forward-compatibility boundary after the official read step.
        rule["kind"] = "unsupported_fixture_rule"
        with patch("region_augmentation.rules.read_t2", return_value=view):
            _, report = self.probe("--tendency-id", tendency_id, "--reference-id", "preserve")
        case, = report["cases"]
        self.assertEqual(case["status"], "unavailable")
        self.assertEqual(case["reasons"], [f"unsupported_t2_rule:unsupported_fixture_rule:{rule['id']}"])
        self.assertIsNone(case["trial"])
