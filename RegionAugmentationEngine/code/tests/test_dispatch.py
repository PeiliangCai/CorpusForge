"""Exercise scoped T2 dispatch through the real workbench and generation CLI."""

from copy import deepcopy
from dataclasses import replace
import os
from pathlib import Path
from shutil import copyfile, which
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from region_augmentation.io import InputError, file_digest, load_json, write_json
from region_augmentation.materials import Lesion, Material, SliceData, UNANNOTATED_KIND, validate_dispatch_materials
from region_augmentation.rules import RuleSet, read_t2


T3 = Path(__file__).resolve().parents[1]
ENV = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}


@unittest.skipUnless(which("node"), "the official T2 reader requires Node")
class DispatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.fixture = Path(directory.name)
        build = subprocess.run(["node", "tests/make_dispatch_fixture.mjs", cls.fixture, sys.executable], cwd=T3, env=ENV,
                               capture_output=True, text=True, timeout=90, check=False)
        if build.returncode:
            raise RuntimeError(build.stderr)
        cls.dispatch = cls.fixture / "dispatch.json"
        cls.materials = cls.fixture / "materials.json"
        cls.manifest = load_json(cls.materials)
        cls.references = [material["id"] for material in cls.manifest["materials"]]

    def setUp(self):
        directory = TemporaryDirectory(dir=self.fixture)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.out = self.root / "batch"

    def cli(self, *arguments, expected=0):
        run = subprocess.run([sys.executable, "-m", "region_augmentation", *map(str, arguments)], cwd=T3, env=ENV,
                             capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(run.returncode, expected, run.stderr)
        return run.stdout.strip() if expected == 0 else run.stderr

    def batch(self, *options, materials=None, dispatch=None, expected=0):
        return self.cli("batch", "--materials", materials or self.materials, "--t2-handoff", dispatch or self.dispatch,
                        "--out", self.out, "--batch-id", "scope-regression", "--round-id", "first", "--count", 2,
                        "--top-k", 1, *options, expected=expected)

    def changed_slice(self, index):
        path = self.root / f"changed-{index}"
        path.mkdir()
        copyfile(self.materials, path / self.materials.name)
        for number, material in enumerate(self.manifest["materials"]):
            source = self.fixture / material["slice"]
            destination = path / source.name
            if index != number:
                copyfile(source, destination)
                continue
            with np.load(source, allow_pickle=False) as data:
                arrays = {key: data[key] for key in data.files}
            arrays["image"][0, 0] += 1
            np.savez_compressed(destination, **arrays)
        return path / self.materials.name

    def test_batch_uses_proven_pairs_and_defaults_with_extra_materials(self):
        view = read_t2(self.dispatch, purpose="dispatch")
        self.assertTrue(all("npzSha256" not in row for row in view["snapshot"]["confirmed_values"]["references"]))
        manifest = deepcopy(self.manifest)
        for material in manifest["materials"]:
            material["slice"] = str(self.fixture / material["slice"])
        manifest["materials"].append({**manifest["materials"][0], "id": "unrelated-CT"})
        extended = self.root / "extended.json"
        write_json(extended, manifest)
        self.assertNotEqual(file_digest(extended), view["dispatchScope"]["materials"]["manifest_sha256"])
        round_manifest = load_json(self.batch("--budget", 50, "--seed", 23, materials=extended))
        self.assertEqual(round_manifest["changed_candidate_count"], 2)
        cases = view["dispatchScope"]["cases"]
        self.assertEqual({(run["tendency_id"], run["material_id"], run["lesion_id"], run["baseline"]["slice"]["sha256"])
                          for run in round_manifest["runs"]},
                         {(case["tendencyId"], case["referenceId"], case["lesionId"], case["sliceSha256"]) for case in cases})
        self.assertTrue(all((run["method"], run["seed"], run["evaluations"], run["parameters"]["margin_px"]) ==
                            ("mscea", 23, 50, 7) for run in round_manifest["runs"]))

    def test_batch_accepts_a_covered_subset_and_rejects_a_manifest_with_no_covered_material(self):
        manifest = deepcopy(self.manifest)
        material = manifest["materials"][0]
        material["slice"] = str(self.fixture / material["slice"])
        subset = self.root / "subset.json"
        write_json(subset, {**manifest, "materials": [{**material, "id": "unrelated-CT"}]})
        self.assertIn("no supplied material is covered", self.batch(materials=subset, expected=2))
        self.assertFalse(self.out.exists())
        write_json(subset, {**manifest, "materials": [material]})
        result = load_json(self.batch(materials=subset))
        self.assertEqual([run["material_id"] for run in result["runs"]], self.references[:1])

    def test_batch_refuses_wrong_source_label_method_and_geometry_before_creating_a_ledger(self):
        changed = self.changed_slice(0)
        self.assertEqual(file_digest(changed), file_digest(self.materials))
        self.assertIn("source slice SHA-256 differs", self.batch(materials=changed, expected=2))
        swapped = deepcopy(self.manifest)
        for material in swapped["materials"]:
            material["slice"] = str(self.fixture / material["slice"])
        target, neighbor = swapped["materials"][0]["lesions"]
        target["label"], neighbor["label"] = neighbor["label"], target["label"]
        wrong_lesion = self.root / "swapped-lesion.json"
        write_json(wrong_lesion, swapped)
        self.assertIn("source lesion ID or label differs", self.batch(materials=wrong_lesion, expected=2))
        self.assertIn("tested search method mscea", self.batch("--method", "mhoa", expected=2))
        self.assertIn("requires --margin-px 7", self.batch("--margin-px", 8, expected=2))
        self.assertFalse(self.out.exists())

    def test_replenishment_checks_scope_before_feedback_and_limits_checks_to_requested_groups(self):
        materials = self.changed_slice(1)
        first = load_json(self.batch("--reference-id", self.references[0], materials=materials))
        candidate, = first["candidates"]
        self.assertEqual(candidate["material_id"], self.references[0])
        feedback_path = self.root / "feedback.json"
        feedback = {
            "schema_version": "t3-t4-feedback-1", "simulated_t4": False, "round_id": "first",
            "batch_id": first["batch_id"], "binding": first["binding"],
            "source": {"producer": "T4", "review_record_ref": "scope-regression-review"},
            "selected": [{"candidate_id": candidate["candidate_id"], "pair_id": "reviewed-pair"}],
            "replenishment": {
                "round_id": "second", "round_number": 2, "missing_count": 1, "requested_candidate_count": 1,
                "groups": [{"tendency_id": candidate["tendency_id"], "tendency_version": candidate["tendency"]["version"],
                            "requested_candidate_count": 1, "reference_ids": self.references[:1]}],
            },
        }
        base = ("replenish", "--t2-handoff", self.dispatch, "--out", self.out, "--input", feedback_path,
                "--seeds", 23, "--top-k", 1)
        ledger = self.out / "ledger.sqlite"
        status = self.out / "status.json"
        before = [file_digest(ledger), file_digest(status)]
        write_json(feedback_path, feedback)
        self.assertIn("tested search method mscea", self.cli(*base, "--materials", materials,
                                                          "--methods", "mscea", "mhoa", expected=2))
        changed_target = self.changed_slice(0)
        self.assertIn("source slice SHA-256 differs", self.cli(*base, "--materials", changed_target, expected=2))
        feedback["replenishment"]["requested_candidate_count"] = 2
        write_json(feedback_path, feedback)
        self.assertIn("source slice SHA-256 differs", self.cli(*base, "--materials", materials, expected=2))
        self.assertEqual([file_digest(ledger), file_digest(status)], before)
        self.assertEqual(len(list((self.out / "rounds").iterdir())), 1)
        feedback["replenishment"]["requested_candidate_count"] = 1
        write_json(feedback_path, feedback)
        self.cli(*base, "--materials", materials)
        after = load_json(status)
        self.assertTrue(after["rounds"][0]["feedback_received"])
        self.assertEqual(after["selected_count"], 1)
        second = load_json(self.out / after["rounds"][1]["details"]["manifest"])
        self.assertEqual([(run["material_id"], run["method"], run["parameters"]["margin_px"]) for run in second["runs"]],
                         [(self.references[0], "mscea", 7)])

    def test_legacy_native_pass_remains_readable_and_requires_new_trial_for_generation(self):
        legacy = self.fixture / "native-pass.json"
        for consumer in ("T3", "T4"):
            view = read_t2(legacy, consumer=consumer, purpose="dispatch")
            self.assertTrue(view["generationReady"])
            self.assertNotIn("dispatchScope", view)
        self.assertIn("existing confirmation", self.batch(dispatch=legacy, expected=2))
        self.assertFalse(self.out.exists())


class DispatchLocalizationTests(unittest.TestCase):
    def test_scope_compares_all_localization_records_from_t3(self):
        evidence = {"approvalSha256": "a" * 64, "evaluationSha256": "b" * 64, "predictionSha256": "c" * 64,
                    "reviewRecordRef": "reviewed-model"}
        localization = {"status": "localized", "purpose": "dispatch", "approval_sha256": "a" * 64,
                        "evaluation_sha256": "b" * 64, "prediction_sha256": "c" * 64,
                        "review_record_ref": "reviewed-model"}
        source_digest = "d" * 64
        rule_set = RuleSet("task", 1, 2, {}, (), {}, "dispatch", False, Path("rules.json"), {"cases": [{
            "tendencyId": "measurement", "referenceId": "raw", "sliceSha256": source_digest,
            "lesionId": "auto-1", "lesionLabel": 1, "localization": evidence,
        }]})
        material = Material("raw", SliceData(None, None, (1, 1), None, None, source_digest),
                            {"material_kind": UNANNOTATED_KIND}, (Lesion("auto-1", 1, {}),), None, localization)
        validate_dispatch_materials((material,), rule_set, ())
        with self.assertRaisesRegex(InputError, "independently approved localization"):
            validate_dispatch_materials((replace(material, localization=None),), rule_set, ())
        for field in ("approval_sha256", "evaluation_sha256", "prediction_sha256", "review_record_ref"):
            with self.subTest(field=field), self.assertRaisesRegex(InputError, "differs from the T2 dispatch scope"):
                different = replace(material, localization={**localization, field: "different"})
                validate_dispatch_materials((different,), rule_set, ())
