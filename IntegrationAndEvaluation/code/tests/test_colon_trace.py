from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
from shutil import copytree
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from IntegrationAndEvaluation.code import check_colon_trace as trace


class ColonTraceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.materials_path = trace.COLON / "materials.json"
        cls.rules_path = trace.COLON / "rules.json"
        cls.materials, cls.materials_digest = trace.load_materials(cls.materials_path)
        cls.rules = trace.load_example_rules(cls.rules_path)
        cls.material, = cls.materials
        cls.lesion, = cls.material.lesions
        cls.tendency, = cls.rules.tendencies
        cls.original_round = trace.COLON.parent / "comparison"

    def audit(self, path):
        return trace.audit_round(path, self.rules, self.materials, self.materials_digest,
                                 expected_source=(self.material.id, self.lesion.id))

    def test_archived_annotated_slice_and_its_candidates(self):
        source = trace.trace_source(self.material, self.lesion, self.tendency)
        _, proof = self.audit(self.original_round / "manifest.json")
        self.assertEqual((source["case_id"], source["axial_index_zero_based"], source["target_pixels"]),
                         ("colon_219", 42, 5994))
        self.assertEqual((proof["candidate_count"], proof["changed_candidate_count"],
                          proof["independent_numeric_and_spatial_readback_count"]), (6, 6, 6))
        self.assertEqual(proof["tendencies"][0]["tendency"], self.tendency.handoff())

    def test_manifest_mode_reads_only_the_supplied_manifest(self):
        manifest = self.original_round / "manifest.json"
        output = StringIO()
        with patch.object(trace, "invoke", side_effect=AssertionError("manifest audit launched replay")), redirect_stdout(output):
            self.assertEqual(trace.main(["--manifest", str(manifest)]), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["mode"], "manifest_audit")
        self.assertEqual(report["engineering_candidate_generation"]["manifest_sha256"], trace.file_digest(manifest))

    def test_replay_retains_the_verified_batch_only_with_batch_out(self):
        invoke = trace.invoke
        generated = []

        def run_batch(*command):
            if command[0] == "node":
                return "test runtime"
            manifest = Path(invoke(*command))
            generated.append((manifest, trace.file_digest(manifest)))
            return str(manifest)

        with TemporaryDirectory() as temp, patch.object(trace, "invoke", side_effect=run_batch), \
                patch.object(trace, "probe_t2", return_value={}), patch.object(trace, "replay_controls", return_value={}):
            root = Path(temp)
            retained = root / "nested" / "first-batch"
            for opts in ([], ["--batch-out", str(retained)]):
                with self.subTest(retain=bool(opts)):
                    output = root / "report.json"
                    self.assertEqual(trace.main([*opts, "--out", str(output)]), 0)
                    artifact = trace.load_json(output)["engineering_candidate_generation"]
                    staged_manifest, verified_sha = generated[-1]
                    self.assertEqual(artifact["rounds"][0]["manifest_sha256"], verified_sha)
                    self.assertFalse(staged_manifest.exists())
                    if opts:
                        paths = artifact["retained_batch"]
                        self.assertEqual(Path(paths["batch_dir"]), retained)
                        self.assertEqual(trace.file_digest(Path(paths["manifest_path"])), verified_sha)
                        self.assertTrue(Path(paths["status_path"]).is_file())
                        self.assertTrue(Path(paths["ledger_path"]).is_file())
                        proof = trace.audit_batch(retained, self.materials_path, self.rules_path)
                        self.assertEqual(proof["generated_candidate_count"], 3)
                    else:
                        self.assertNotIn("retained_batch", artifact)
                        self.assertFalse(retained.exists())

    def test_batch_out_refuses_collisions_and_manifest_mode_before_replay(self):
        with TemporaryDirectory() as temp, patch.object(trace, "replay", side_effect=AssertionError("replay unexpectedly started")):
            root = Path(temp)
            existing = root / "existing"
            existing.mkdir()
            status = existing / "status.json"
            status.write_text("previous batch", encoding="utf-8")
            new = root / "new"
            symlink = root / "symlink"
            symlink.symlink_to(new)
            cases = (
                (["--batch-out", str(existing)], "new directory"),
                (["--batch-out", str(symlink)], "new directory"),
                (["--batch-out", str(new), "--out", str(new / "status.json")], "replace a T3 batch artifact"),
                (["--batch-out", str(new), "--manifest", str(self.original_round / "manifest.json")], "not allowed with"),
            )
            for args, message in cases:
                with self.subTest(args=args), redirect_stderr(StringIO()) as stderr, self.assertRaises(SystemExit) as error:
                    trace.main(args)
                self.assertEqual(error.exception.code, 2)
                self.assertIn(message, stderr.getvalue())
            self.assertEqual(status.read_text(encoding="utf-8"), "previous batch")
            self.assertFalse(new.exists())

    def test_swapped_source_volume_and_npz_are_rejected(self):
        for kind, mutate, pattern in (
            ("label volume", lambda src: src["training_entry"].update(label="./labelsTr/colon_207.nii.gz"),
             "label volume metadata"),
            ("slice digest", lambda src: src["slice"].update(sha256="0" * 64), "source NPZ digest"),
        ):
            with self.subTest(kind=kind):
                provenance = deepcopy(self.material.provenance)
                mutate(provenance)
                with self.assertRaisesRegex(trace.InputError, pattern):
                    trace.trace_source(replace(self.material, provenance=provenance), self.lesion, self.tendency)

    def test_tampered_manifest_binding_lesion_and_tendency_tally_are_rejected(self):
        def change_binding(manifest):
            manifest["binding"]["config_revision"] += 1

        def change_lesion(manifest):
            manifest["candidates"][0]["lesion"]["id"] = "different-lesion"

        def change_tally(manifest):
            manifest["tendencies"][0]["candidate_count"] -= 1

        for mutate, pattern in ((change_binding, "rule binding"), (change_lesion, "different source slice, lesion or annotation"),
                                (change_tally, "tendency counts")):
            with self.subTest(tamper=mutate.__name__), TemporaryDirectory() as temp:
                root = Path(temp)
                copytree(self.original_round, root, dirs_exist_ok=True)
                path = root / "manifest.json"
                manifest = trace.load_json(path)
                mutate(manifest)
                trace.write_json(path, manifest)
                with self.assertRaisesRegex(trace.InputError, pattern):
                    self.audit(path)

    def test_damaged_candidate_npz_is_rejected_by_official_readback(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            copytree(self.original_round, root, dirs_exist_ok=True)
            path = root / "manifest.json"
            candidate = trace.load_json(path)["candidates"][0]
            (root / candidate["candidate"]["slice"]["path"]).write_bytes(b"damaged candidate NPZ")
            with self.assertRaisesRegex(trace.InputError, "missing or changed handoff artifact"):
                self.audit(path)

    def test_initial_round_counters_are_reconciled_from_the_ledger(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            trace.invoke(sys.executable, "-m", "region_augmentation", "batch", "--materials", self.materials_path,
                         "--example-rules", self.rules_path, "--out", root, "--batch-id", "t5-test", "--round-id", "initial",
                         "--count", "3", *trace.SEARCH)
            proof = trace.audit_batch(root, self.materials_path, self.rules_path)
            self.assertEqual((proof["generated_candidate_count"], proof["changed_candidate_count"],
                              proof["ledger_selected_pair_count"], proof["missing_count"], proof["remaining_candidate_limit"]),
                             (3, 3, 0, 1, 6))
            self.assertEqual(proof["stop_reason"], "awaiting_feedback")
            status_path = root / "status.json"
            status = trace.load_json(status_path)
            status["tendencies"][0]["candidate_count"] = 1
            trace.write_json(status_path, status)
            with self.assertRaisesRegex(trace.InputError, "reverse aggregation differs"):
                trace.audit_batch(root, self.materials_path, self.rules_path)


if __name__ == "__main__":
    unittest.main()
