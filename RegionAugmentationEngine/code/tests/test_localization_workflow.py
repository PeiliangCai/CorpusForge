"""Exercise independent reference scoring and unannotated CLI generation."""

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from shutil import which
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from region_augmentation.__main__ import main
from region_augmentation.colon_locator import LAYERS, WEIGHT_FORMAT
from region_augmentation.io import InputError, file_digest, load_json, write_json
from region_augmentation.localization import (
    APPROVAL_SCHEMA, MODEL_SCHEMA, load_localization_approval, resolve_localizations, write_instances,
)
from region_augmentation.localization_study import evaluate_study, freeze_predictions, match_instances
from region_augmentation.materials import load_materials, match, read_slice
from region_augmentation.rules import load_example_rules
from region_augmentation.verify import verify_handoff


T3_ROOT = Path(__file__).resolve().parents[1]
SCOPE = {"dataset": "controlled-axial-colon", "cancer_type": "colon", "modality": "CT", "scope": "single_axial_slice"}
SPACING = (3.0, 3.0)


def _synthetic_ct(path, centers, *, annotated=False):
    row, col = np.indices((48, 48))
    labels = np.zeros(row.shape, dtype=np.int32)
    for label, (r, c) in enumerate(centers, 1):
        inside = ((row - r) / 5) ** 2 + ((col - c) / 7) ** 2 <= 1
        labels[inside] = label
    image = (np.where(labels != 0, 150, -100) + 0.3 * row + 0.2 * col).astype(np.float32)
    arrays = {"image": image, "spacing_mm": SPACING}
    if annotated:
        arrays["lesion_labels"] = labels
    np.savez_compressed(path, **arrays)
    return labels


def _intensity_fixture_weights(path):
    arrays = {"format": WEIGHT_FORMAT, "threshold": 0.5}
    for layer, shape in LAYERS.items():
        arrays[f"{layer}.weights"] = np.zeros(shape, dtype=np.float32)
        arrays[f"{layer}.bias"] = np.zeros(shape[0], dtype=np.float32)
    arrays["encoder_0_in.weights"][0, 0, 1, 1] = 1
    arrays["encoder_0_out.weights"][0, 0, 1, 1] = 1
    arrays["decoder_0_in.weights"][0, 12, 1, 1] = 1
    arrays["decoder_0_out.weights"][0, 0, 1, 1] = 1
    arrays["logit.weights"][0, 0, 0, 0] = 20
    arrays["logit.bias"][0] = -10
    np.savez_compressed(path, **arrays)


def _record(material_id, **overrides):
    return {**SCOPE, "material_kind": "unannotated_axial_ct", "source_id": f"new-{material_id}",
            "id": material_id, "slice": f"{material_id}.npz", **overrides}


class LocalizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name)
        root = cls.root
        cls.model = root / "model.json"
        cls.report = root / "evaluation.json"
        cls.protocol = root / "protocol.json"
        cls.freeze_root = root / "frozen"
        cls.approval = root / "approval.json"
        cls.inputs = root / "inputs.json"
        cls.references = root / "references.json"
        artifact = root / "weights.npz"
        _intensity_fixture_weights(artifact)
        write_json(cls.model, {
            "schema_version": MODEL_SCHEMA, "id": "controlled-image-signal", "version": "1",
            "adapter": "msd_colon_2d_v1", "adapter_sha256": file_digest(T3_ROOT / "region_augmentation/colon_locator.py"),
            "artifact": {"path": artifact.name, "sha256": file_digest(artifact)}, "scope": SCOPE,
            "training_source_ids": ["development-only"],
        })
        protocol = load_json(T3_ROOT / "evidence/functional-stage/localization/protocol.json")
        protocol["purpose"] = "controlled_fixture"
        protocol["cohort"].update(SCOPE)
        protocol["cohort"]["case_ids_in_release_order"] = ["held-out"]
        protocol["augmentation"]["axial_index_stride"] = 1
        protocol["augmentation"]["closed_diameter_increase_interval_mm"] = [1.0, 15.0]
        write_json(cls.protocol, protocol)
        scans, references = [], []
        for index, centers in enumerate((((24, 22),), ())):
            name = f"holdout-{index}"
            ct = root / f"ct-{index}.npz"
            reference = _synthetic_ct(ct, centers)
            scans.append({**SCOPE, "id": name, "source_id": "held-out", "axial_index": index,
                          "image_path": ct.name, "image_sha256": file_digest(ct)})
            references.append((name, reference))
        write_json(cls.inputs, {"schema_version": "t3-localization-inputs-1", "selection_protocol": "both fixed layers",
                                "cases": scans})
        cls.predictions = freeze_predictions(cls.inputs, cls.model, cls.protocol, cls.freeze_root)
        refs = []
        for name, labels in references:
            ref = root / f"{name}-independent.npz"
            write_instances(ref, labels)
            refs.append({"id": name, "reference_path": ref.name, "reference_sha256": file_digest(ref)})
        write_json(cls.references, {"schema_version": "t3-localization-references-1", "cases": refs,
                                    "prediction_freeze_sha256": file_digest(cls.predictions),
                                    "released_at_utc": datetime.now(timezone.utc).isoformat()})
        evaluate_study(cls.inputs, cls.predictions, cls.references, cls.protocol, cls.report,
                       artifacts_root=root / "study-artifacts")
        write_json(cls.approval, {
            "schema_version": APPROVAL_SCHEMA, "purpose": "engineering_example", "scope": SCOPE,
            "review_record_ref": "controlled-fixture-review",
            "model": {"path": cls.model.name, "sha256": file_digest(cls.model)},
            "evaluation": {"path": cls.report.name, "sha256": file_digest(cls.report)},
        })

    def setUp(self):
        temporary = TemporaryDirectory(dir=self.root)
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)
        self.materials = self.output / "materials.json"
        self.rules = self.output / "rules.json"
        _synthetic_ct(self.output / "raw.npz", ((13, 15), (34, 32)))
        _synthetic_ct(self.output / "empty.npz", ())
        _synthetic_ct(self.output / "manual.npz", ((22, 19),), annotated=True)
        manual = {
            "id": "manual", "slice": "manual.npz", "material_kind": "annotated_axial_ct",
            "modality": "CT", "scope": "single_axial_slice", "annotation_source": "supplied-test-annotation",
            "lesions": [{"id": "manual-target", "label": 1,
                         "findings": {"bounds": {"status": "present", "basis": "independent test annotation"}}}],
        }
        self.records = [_record("raw"), _record("empty"), _record("mri", slice="raw.npz", modality="MR"),
                        _record("lung", slice="raw.npz", cancer_type="lung"),
                        _record("other", slice="raw.npz", dataset="unreviewed-source"), manual]
        write_json(self.materials, {"schema_version": "t3-materials-1", "materials": self.records})
        write_json(self.rules, {"schema_version": "t3-example-rules-1", "task_id": "automatic-controlled-workflow",
                                "target_count": 8, "candidate_limit": 15,
                                "tendencies": [{"id": "bounds", "original_text": "Model target and axial diameter",
                                                "source": {"kind": "engineering_example", "reference": "controlled test",
                                                           "automatic_localization": {
                                                               "criterion": "model_target_presence_and_axial_diameter",
                                                               "dataset": SCOPE["dataset"], "cancer_type": SCOPE["cancer_type"],
                                                           }},
                                                "interval_mm": [15.0, 75.0]}]})

    def _cli(self, *args, expected=0):
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = main([str(argument) for argument in args])
        self.assertEqual(status, expected, stderr.getvalue())
        return Path(stdout.getvalue().strip()) if stdout.getvalue().strip() else stderr.getvalue()

    def _generation(self, output, *, materials=None):
        return ("--materials", materials or self.materials, "--example-rules", self.rules, "--method", "mscea",
                "--budget", 20, "--population", 6, "--top-k", 1, "--out", self.output / output)

    def _approval_args(self, path=None):
        path = path or self.approval
        return ("--localization-approval", path, "--localization-approval-sha256", file_digest(path))

    def test_controlled_study_passes_both_gates_and_replays_independent_reference(self):
        report = load_json(self.report)
        self.assertEqual(report["cohort_kind"], "controlled_fixture")
        self.assertTrue(report["engineering_eligible"], report["gates"])
        self.assertEqual(report["formal_dispatch_approval"], "not_issued")
        self.assertEqual(report["localization"]["overall"]["target_recall"]["value"], 1)
        self.assertEqual(report["localization"]["overall"]["negative_slice_specificity"]["value"], 1)
        downstream = report["augmentation"]["overall"]
        self.assertEqual(downstream["paired_pass_counts"]["both_arms"], 1)
        self.assertEqual(downstream["reference_arm"]["evaluations"], downstream["prediction_arm"]["evaluations"])
        task = report["augmentation"]["slices"][0]["tasks"][0]
        assessed = [row for attempt in task["prediction"]["attempts"] for row in attempt["assessments"]]
        self.assertTrue(any(row["changed_reference_label_pixels"] > 0 and row["actual_field_replayed"] for row in assessed))

    def test_mixed_batch_uses_new_same_scope_ct_and_skips_unavailable_ct(self):
        without = self._cli("batch", *self._generation("without"), "--batch-id", "mixed", "--round-id", "first", "--count", 6)
        unapproved = load_json(without)
        self.assertEqual({run["material_id"] for run in unapproved["runs"]}, {"manual"})
        self.assertTrue(all(row["reasons"] == ["automatic_localization_not_authorized"] for row in unapproved["skipped"]))
        self.assertTrue(all(row["next_action"] == "supply_independent_lesion_annotation_or_skip" for row in unapproved["skipped"]))
        with_approval = self._cli("batch", *self._generation("with"), *self._approval_args(),
                                  "--batch-id", "mixed", "--round-id", "first", "--count", 6)
        approved = load_json(with_approval)
        self.assertEqual({(run["material_id"], run["lesion_id"]) for run in approved["runs"]},
                         {("raw", "auto-1"), ("raw", "auto-2"), ("manual", "manual-target")})
        skips = {item["material_id"]: item["reasons"][0] for item in approved["skipped"]}
        self.assertEqual(skips["empty"], "automatic_localization_empty_prediction")
        self.assertEqual({skips[key] for key in ("mri", "lung", "other")}, {"automatic_localization_model_scope_mismatch"})
        readback = verify_handoff(with_approval)
        self.assertEqual(readback["reviewed_candidate_count"], approved["candidate_count"])
        self.assertGreater(approved["candidate_count"], 0)
        raw_candidates = [candidate for candidate in approved["candidates"] if candidate["material_id"] == "raw"]
        self.assertGreater(len(raw_candidates), 0)
        for candidate in raw_candidates:
            original = candidate["original"]
            self.assertEqual(candidate["lesion"]["source_finding"]["status"], "model_localized")
            raw = with_approval.parent / original["localization"]["raw_slice"]["path"]
            self.assertIsNone(read_slice(raw, allow_unannotated=True).labels)

    def test_localize_and_single_reuse_same_source_annotation_reference(self):
        preview = self._cli("localize", "--slice", self.output / "raw.npz", "--material-id", "raw", "--source-id", "new-raw",
                            "--dataset", SCOPE["dataset"], "--cancer-type", "colon", *self._approval_args(),
                            "--out", self.output / "localize")
        prepared = load_json(preview)
        self.assertEqual(prepared["candidate_count"], 0)
        localization = prepared["automatic_localization"][0]
        self.assertEqual(localization["status"], "localized")
        self.assertEqual([row["id"] for row in localization["lesions"]], ["auto-1", "auto-2"])
        single = self._cli("single", *self._generation("single"), *self._approval_args(), "--reference-id", "raw")
        material = load_json(single)
        self.assertEqual(material["automatic_localization"][0]["annotation_ref"], localization["annotation_ref"])
        candidates = material["candidates"]
        self.assertTrue(all(row["spatial_checks_pass"] for row in verify_handoff(single)["assessments"]))
        self.assertGreater(len(candidates), 0)
        prediction = single.parent / candidates[0]["original"]["localization"]["label_artifact"]["path"]
        prediction.write_bytes(b"modified prediction")
        self.assertRaisesRegex(InputError, "localization label_artifact has changed", verify_handoff, single)

    def test_unreviewed_engineering_text_cannot_use_automatic_observation(self):
        rules = load_json(self.rules)
        tendency = rules["tendencies"][0]
        tendency["original_text"] = "Target must be in the ascending colon and meet a diameter interval"
        tendency["source"].pop("automatic_localization")
        write_json(self.rules, rules)
        result = self._cli("single", *self._generation("qualitative"), *self._approval_args(), "--reference-id", "raw")
        self.assertEqual(load_json(result)["skipped"][0]["reasons"],
                         ["automatic_localization_requires_independent_source_finding"])
        supplied = self._cli("single", *self._generation("manual"), *self._approval_args(), "--reference-id", "manual")
        self.assertGreater(load_json(supplied)["candidate_count"], 0)

    def test_invalid_approval_wrong_model_version_and_failure_report_do_not_bind(self):
        wrong_bundle = self.output / "wrong-approval.json"
        wrong_model = self.output / "version-2.json"
        model = load_json(self.model)
        model["version"] = "2"
        model["artifact"]["path"] = str(self.model.parent / model["artifact"]["path"])
        write_json(wrong_model, model)
        approval = load_json(self.approval)
        approval["model"] = {"path": str(wrong_model), "sha256": file_digest(wrong_model)}
        approval["evaluation"]["path"] = str(self.report)
        write_json(wrong_bundle, approval)
        path = self._cli("single", *self._generation("wrong-version"), *self._approval_args(wrong_bundle), "--reference-id", "raw")
        row = load_json(path)["automatic_localization"][0]
        self.assertEqual(row["reason"], "automatic_localization_approval_invalid")
        self.assertIn("model identity", row["diagnostic"])
        failed_evaluation = self.output / "failure.json"
        evaluation = load_json(self.report)
        evaluation["gates"]["augmentation"]["status"] = "fail"
        write_json(failed_evaluation, evaluation)
        approval["model"] = {"path": str(self.model), "sha256": file_digest(self.model)}
        approval["evaluation"] = {"path": str(failed_evaluation), "sha256": file_digest(failed_evaluation)}
        write_json(wrong_bundle, approval)
        path = self._cli("single", *self._generation("wrong-gate"), *self._approval_args(wrong_bundle), "--reference-id", "raw")
        self.assertIn("must both pass", load_json(path)["automatic_localization"][0]["diagnostic"])
        no_trust = self._cli("single", *self._generation("no-trust"), "--localization-approval", self.approval,
                             "--reference-id", "raw")
        self.assertEqual(load_json(no_trust)["candidate_count"], 0)

    def test_dispatch_policy_cannot_reuse_controlled_fixture(self):
        approval = load_json(self.approval)
        approval["purpose"] = "dispatch"
        approval["model"]["path"] = str(self.model)
        approval["evaluation"]["path"] = str(self.report)
        fixture_approval = self.output / "fixture-dispatch.json"
        write_json(fixture_approval, approval)
        result = self._cli("localize", "--materials", self.materials, "--purpose", "dispatch", *self._approval_args(fixture_approval),
                           "--out", self.output / "dispatch")
        rows = load_json(result)["automatic_localization"]
        self.assertTrue(all("requires an independent real CT evaluation" in row["diagnostic"] for row in rows))

    def test_dispatch_material_intersection_uses_the_frozen_prediction_reference(self):
        # Isolate the formal material check after policy authorization using a controlled contract fixture.
        materials, digest = load_materials(self.materials)
        rules = load_example_rules(self.rules)
        resolved, _ = resolve_localizations(materials, digest, purpose=rules.purpose, tendencies=rules.tendencies,
                                            path=self.approval, expected_sha256=file_digest(self.approval))
        source = resolved[0]
        binding = {**source.localization, "purpose": "dispatch"}
        t2_ref = {"image_ref": binding["image_ref"], "annotation_ref": binding["annotation_ref"], "cancer_type": "colon"}
        source = replace(source, record={**source.record, "t2_reference": t2_ref}, localization=binding)
        tendency = replace(rules.tendencies[0], references=frozenset({"raw"}),
                           rules=(*rules.tendencies[0].rules, {"kind": "batch_share"}))
        reference = {"imageRef": binding["image_ref"], "annotationRef": binding["annotation_ref"],
                     "cancerType": "colon", "lesionRef": "auto-2", "modality": "CT", "scope": "single_axial_slice",
                     "pixelSpacingMm": list(SPACING), "npzSha256": source.data.sha256}
        dispatch = replace(rules, purpose="dispatch", references={"raw": reference})
        lesion, reasons = match(source, tendency, dispatch)
        self.assertEqual((lesion.id, reasons), ("auto-2", []))
        reference["annotationRef"] = t2_ref["annotation_ref"] = "manual-or-substituted-reference"
        self.assertEqual(match(source, tendency, dispatch)[1], ["t2_reference_not_bound_to_automatic_prediction"])

    @unittest.skipUnless(which("node"), "an official T2 review bundle requires Node.js")
    def test_official_review_probes_approved_source_under_controlled_deployment_authority(self):
        preview = self._cli("localize", "--materials", self.materials, *self._approval_args(),
                            "--out", self.output / "localize")
        localized = load_json(preview)["automatic_localization"][0]
        binding = self.output / "localization-binding.json"
        write_json(binding, {**localized, "cancer_type": SCOPE["cancer_type"],
                             "lesion_id": "auto-1", "interval_mm": [40, 65]})
        review = self.output / "t2-review.json"
        subprocess.run(["node", str(T3_ROOT / "examples/make_t2_localization_review.mjs"), str(review), str(binding)],
                       capture_output=True, check=True, text=True)
        row = self.records[0].copy()
        row["t2_reference"] = {"image_ref": localized["image_ref"], "annotation_ref": localized["annotation_ref"],
                               "cancer_type": SCOPE["cancer_type"]}
        write_json(self.materials, {"schema_version": "t3-materials-1", "materials": [row]})
        options = ("capability", "--t2-handoff", review, "--materials", self.materials, "--t2-purpose", "review",
                   "--budget", 20, "--population", 6)
        unauthorized = self._cli(*options, "--out", self.output / "unauthorized", *self._approval_args())
        rejected = load_json(unauthorized)
        self.assertFalse(rejected["engineering_only"])
        self.assertEqual(rejected["cases"][0]["reasons"], ["automatic_localization_approval_invalid"])
        self.assertIn("does not authorize", rejected["cases"][0]["material"]["automatic_localization"]["diagnostic"])
        # The authority is injected only after checking the real controlled-CT model and engineering report.
        policy = load_localization_approval(self.approval, file_digest(self.approval), "engineering_example")
        controlled_dispatch = replace(policy, purpose="dispatch")
        with patch("region_augmentation.localization.load_localization_approval", return_value=controlled_dispatch) as trust:
            accepted = self._cli(*options, "--out", self.output / "positive", *self._approval_args())
        trust.assert_called_once_with(self.approval, file_digest(self.approval), "dispatch")
        report = load_json(accepted)
        self.assertFalse(report["dispatch_authorized"])
        self.assertFalse(report["t2_handoff"]["generation_ready"])
        self.assertFalse(report["counts_toward_candidate_limit"])
        case = report["cases"][0]
        self.assertEqual(case["status"], "numeric_candidate_found", case)
        self.assertEqual(case["source_lesion"]["observation"]["basis"], localized["annotation_ref"])
        self.assertTrue(all(row["automatic_localization"]["prediction_sha256"] == localized["prediction_sha256"]
                            for row in case["trial"]["independent_readback"]))
        self.assertEqual({item.suffix for item in accepted.parent.iterdir()}, {".json", ".sha256"})

    def test_bare_ct_without_scale_requests_metadata_before_inference(self):
        path = self.output / "unscaled.npz"
        np.savez_compressed(path, image=np.zeros((48, 48), dtype=np.int16))
        result = self._cli("localize", "--slice", path, "--material-id", "unscaled", "--source-id", "new-unscaled",
                           "--dataset", SCOPE["dataset"], "--cancer-type", "colon", *self._approval_args(),
                           "--out", self.output / "unscaled")
        record = load_json(result)["automatic_localization"][0]
        self.assertEqual((record["reason"], record["action"]),
                         ("source_spacing_missing", "supply_physical_pixel_spacing_metadata_or_skip"))

    def test_wrong_geometry_from_adapter_is_reported_on_that_input(self):
        class FaultyPrediction:
            def predict(self, image, spacing):
                return np.zeros((5, 5), dtype=np.int32)

        with patch("region_augmentation.localization._load_adapter", return_value=FaultyPrediction()):
            path = self._cli("batch", *self._generation("broken"), *self._approval_args(),
                             "--batch-id", "broken", "--round-id", "first", "--count", 5)
        document = load_json(path)
        outcomes = {row["material_id"]: row for row in document["automatic_localization"]}
        self.assertEqual(outcomes["raw"]["reason"], "automatic_localization_prediction_failed")
        self.assertEqual({run["material_id"] for run in document["runs"]}, {"manual"})

    def test_early_or_incomplete_reference_disclosure_is_rejected(self):
        invalid = load_json(self.references)
        invalid["prediction_freeze_sha256"] = "0" * 64
        refs = self.output / "invalid-refs.json"
        write_json(refs, invalid)
        with self.assertRaisesRegex(InputError, "not bound to a prior prediction freeze"):
            evaluate_study(self.inputs, self.predictions, refs, self.protocol, self.output / "wrong.json",
                           artifacts_root=self.output / "bad")

    def test_voxel_spacing_and_multi_target_assignment(self):
        reference, prediction = np.zeros((12, 14), dtype=np.int32), np.zeros((12, 14), dtype=np.int32)
        reference[2:6, 2:6] = 1
        reference[1:4, 10:13] = 2
        prediction[3:7, 2:6] = 9
        prediction[8:11, 10:13] = 10
        paired = match_instances(reference, prediction, (2.0, 1.0), 0.5)
        pair = paired["matches"][0]
        self.assertEqual(len(paired["matches"]), 1)
        self.assertEqual((pair["reference_label"], pair["prediction_label"]), (1, 9))
        self.assertAlmostEqual(pair["iou"], 0.6)
        self.assertAlmostEqual(pair["dice"], 0.75)
        self.assertAlmostEqual(pair["hd95_mm"], 2.0)
        self.assertEqual([row["status"] for row in paired["reference_targets"]], ["matched", "missed"])
        self.assertEqual([row["status"] for row in paired["prediction_targets"]], ["matched", "extra"])
