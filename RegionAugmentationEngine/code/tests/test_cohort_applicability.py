"""Check that zero-candidate readback preserves the scope and source of a rejection."""

from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from examples.make_engineering_inputs import make_engineering_inputs
from region_augmentation.__main__ import main
from region_augmentation.io import InputError, file_digest, load_json, write_json
from region_augmentation.rules import load_example_rules, load_t2_rules
from region_augmentation.verify import verify_handoff


class ApplicabilityTests(unittest.TestCase):
    def setUp(self):
        sandbox = TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.inputs = self.root / "inputs"
        make_engineering_inputs(self.inputs)

    def cli(self, *args):
        with redirect_stdout(StringIO()):
            self.assertEqual(main([str(value) for value in args]), 0)

    def test_batch_zero_retains_actual_and_missing_observation_bases(self):
        materials_path = self.inputs / "materials.json"
        materials = load_json(materials_path)
        first, _, missing = materials["materials"]
        tendency_id = "example-unavailable"
        basis = "肿瘤标注缺少可核查的升结肠定位依据。"
        first["lesions"][0]["findings"][tendency_id] = {"status": "unverified", "basis": basis}
        del first["lesions"][1]["findings"][tendency_id]
        materials["materials"] = [first, missing]
        write_json(materials_path, materials)

        rules_path = self.inputs / "rules.json"
        rules = load_json(rules_path)
        row = next(row for row in rules["tendencies"] if row["id"] == tendency_id)
        row["original_text"] = "仅在定位记录证实病灶位于升结肠时，将同一病灶的最大轴位长径调至 8 至 10 毫米。"
        rules["tendencies"] = [row]
        write_json(rules_path, rules)
        expected_tendency = load_example_rules(rules_path).tendencies[0].handoff()

        output = self.root / "batch"
        self.cli("batch", "--materials", materials_path, "--example-rules", rules_path, "--out", output,
                 "--batch-id", "finding-control", "--round-id", "initial", "--count", 2, "--budget", 1)
        self.cli("status", "--out", output)
        status = load_json(output / "status.json")
        self.assertTrue(status["final"])
        self.assertEqual(status["stop_reason"], "material_unavailable")
        path = output / status["rounds"][0]["details"]["manifest"]
        manifest = load_json(path)
        self.assertEqual(manifest["runs"], [])
        self.assertEqual(manifest["candidate_count"], 0)
        status_tendencies = [dict(tendency) for tendency in status["tendencies"]]
        self.assertEqual([tendency.pop("selected_pair_count") for tendency in status_tendencies], [0])
        self.assertEqual(status_tendencies, manifest["tendencies"])
        self.assertEqual(status["tendencies"][0]["tendency"], expected_tendency)
        self.assertEqual(status["tendencies"][0]["zero_result_reasons"], ["source_finding_unverified", "source_lesion_missing"])
        unverified, no_annotation = manifest["skipped"]
        self.assertEqual(unverified["reasons"], ["source_finding_unverified"])
        self.assertEqual(unverified["source_findings"], [
            {"lesion_id": first["lesions"][0]["id"], "label": 1, "status": "unverified", "basis": basis},
            {"lesion_id": first["lesions"][1]["id"], "label": 2, "status": "unverified", "basis": None},
        ])
        self.assertEqual(no_annotation["reasons"], ["source_lesion_missing"])
        self.assertNotIn("source_findings", no_annotation)
        self.assertEqual(no_annotation["source_material"]["slice_sha256"], file_digest(self.inputs / missing["slice"]))

        report = verify_handoff(path)
        self.assertEqual(report["zero_candidate_tendencies"], manifest["tendencies"])
        self.assertEqual(report["generation_skipped"], manifest["skipped"])
        self.assertEqual(report["reviewed_candidate_count"], 0)

        tampered = path.parent / "tampered.json"
        manifest["tendencies"][0]["tendency"]["original_text"] = "将长径调至 8 至 10 毫米。"
        write_json(tampered, manifest)
        with self.assertRaisesRegex(InputError, "zero-candidate tendency"):
            verify_handoff(tampered)

        legacy = path.parent / "legacy.json"
        del manifest["tendencies"][0]["tendency"]
        for skipped in manifest["skipped"]:
            del skipped["source_material"]
            skipped.pop("source_findings", None)
        write_json(legacy, manifest)
        legacy_report = verify_handoff(legacy)
        self.assertEqual(legacy_report["reviewed_candidate_count"], 0)
        self.assertNotIn("zero_candidate_tendencies", legacy_report)
        self.assertNotIn("generation_skipped", legacy_report)

    @unittest.skipUnless(which("node"), "the official T2 reader requires Node")
    def test_t2_zero_readback_preserves_official_tendency_source(self):
        fixture = Path(__file__).resolve().parents[1] / "evidence/engineering-2026-11-24/t2/preflight-bundle.json"
        rule_set = load_t2_rules(fixture, purpose="preflight")
        output = self.root / "t2"
        self.cli("single", "--materials", self.inputs / "materials.json", "--t2-handoff", fixture,
                 "--t2-purpose", "preflight", "--reference-id", "engine-03", "--out", output)
        report = verify_handoff(output / "manifest.json")
        self.assertEqual(report["binding"], rule_set.binding)
        expected = {tendency.id: tendency.handoff() for tendency in rule_set.tendencies}
        readback = {row["tendency_id"]: row["tendency"] for row in report["zero_candidate_tendencies"]}
        self.assertEqual(readback, expected)
        self.assertTrue(all(tendency["source"]["sourceRef"] for tendency in readback.values()))


if __name__ == "__main__":
    unittest.main()
