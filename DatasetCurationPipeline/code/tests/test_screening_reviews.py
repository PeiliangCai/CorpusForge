"""Regression checks for independent T4 readings of archived native manifests."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from shutil import copytree, which
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from dataset_curation._screening_findings import _feature_groups, _measurement_only
from dataset_curation._screening_pixels import array_digest
from dataset_curation.screening import ScreeningError, read_preflight, read_t2_handoff, screen_round


REPO = Path(__file__).resolve().parents[3]
T3_EVIDENCE = REPO / "RegionAugmentationEngine/code/evidence"
FINDINGS = T3_EVIDENCE / "functional-stage/findings"
ENGINEERING = T3_EVIDENCE / "engineering-2026-11-24/batch"


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding="utf-8")


def round_manifest(place):
    return next(place.glob("rounds/*/manifest.json"))


def independent_fixture(manifest_path, *, binding=None, margin="present", neighbor=None):
    """Construct explicit readings for the controlled test fixture, without claiming clinical observations."""
    manifest = load(manifest_path)
    row, = manifest["candidates"]
    tendency = row["tendency"]
    concepts = {"oval_shape": "present", "clear_margin": "present", "spiculation": "absent", "lobulation": "possible"}
    observation = {
        "candidate_id": row["candidate_id"], "lesion_id": row["lesion"]["id"],
        "source_sha256": row["original"]["slice"]["sha256"], "candidate_sha256": row["candidate"]["slice"]["sha256"],
        "tendency_id": row["tendency_id"], "rules_version": (binding or manifest["binding"])["rules_version"],
        "reviewer": {"kind": "human", "id": "controlled-test-reader", "reference": "fixture://controlled-t4-reading"},
        "concepts": {key: {"source": value, "candidate": value, "basis": "预设工程对照观察。"}
                     for key, value in concepts.items()},
        "applicability": {"status": "pass", "basis": "核对同一合成轴位切片左半区内标注 1 及匹配窗设。"},
        "whole_statement": {"original_text": tendency["original_text"], "adopted_text": tendency["adopted_text"],
                            "source": "pass", "candidate": "pass", "basis": "工程控制案的整条原句及同病灶核验输入。",
                            "candidate_text": tendency["adopted_text"]},
    }
    observation["concepts"]["clear_margin"]["candidate"] = margin
    if neighbor:
        observation["neighboring_structures"] = {"status": neighbor, "basis": "工程控制案的邻近未标注结构核查。"}
    return {"schema_version": "t4-independent-observations-1", "observations": [observation]}


class ScreeningReviewTests(unittest.TestCase):
    def test_millimetre_unit_phrase_keeps_pure_measurement_without_removing_other_claims(self):
        diameter = "同一病灶最大轴位长径"
        for phrase in ("，毫米。", "以毫米为单位测量。", "以毫米测量。", "以 mm 为单位。"):
            with self.subTest(phrase=phrase):
                self.assertTrue(_measurement_only(diameter + phrase))
        for phrase in (
            "以毫米为单位测量，边缘分叶。",
            "以毫米为单位测量，未见分叶。",
            "仅在门静脉期以毫米为单位测量。",
            "以厘米为单位测量。",
            "以平方毫米为单位测量。",
            "以毫米为单位测量，核对组织纹理。",
        ):
            with self.subTest(phrase=phrase):
                self.assertFalse(_measurement_only(diameter + phrase))

    def test_negated_disjunction_requires_both_findings_absent(self):
        self.assertEqual(_feature_groups("同一病灶未见毛刺或分叶。"), [[("spiculation", "absent")], [("lobulation", "absent")]])
        self.assertEqual(_feature_groups("同一病灶未见毛刺或未见分叶。"), [[("spiculation", "absent"), ("lobulation", "absent")]])
        self.assertEqual(_feature_groups("同一病灶分叶的可能性。"), [[("lobulation", "possible")]])

    def test_public_single_slice_and_other_lesion_protection(self):
        single = screen_round(T3_EVIDENCE / "msd-colon-219/comparison/manifest.json")
        self.assertEqual(single["review_counts"]["passed"], 6)
        self.assertEqual(single["mode"], "engineering")
        self.assertTrue(single["engineering_only"])
        facts = single["reviews"][0]["facts"]
        self.assertAlmostEqual(facts["source_diameter_mm"], 79.31611527664555)
        self.assertAlmostEqual(facts["candidate_diameter_mm"], 81.00598122447889)
        self.assertEqual(facts["spacing_mm"], [0.703125, 0.703125])
        self.assertIsNone(facts["verified_tendency_text"])

        multi_path = T3_EVIDENCE / "msd-colon-cohort/cases/colon_207-protection/comparison/manifest.json"
        report = screen_round(multi_path)
        self.assertEqual(report["review_counts"]["passed"], 5)
        for review in report["reviews"]:
            facts = review["facts"]
            self.assertEqual(facts["other_lesion_count"], 1)
            self.assertEqual(facts["protected_image_pixels"], 0)
            self.assertEqual(facts["other_lesion_label_mismatch_pixels"], 0)

    def test_unchanged_counts_and_zero_tendencies_survive(self):
        reports = {p: screen_round(p) for p in ENGINEERING.glob("rounds/*/manifest.json")}
        by_round = {item["round_id"]: item for item in reports.values()}
        initial = by_round["initial"]
        self.assertEqual(initial["candidate_count"], 4)
        self.assertEqual(initial["review_counts"]["passed"], 3)
        self.assertEqual(by_round["replenishment"]["review_counts"]["passed"], 3)
        unchanged, = [row for row in initial["reviews"] if row["status"] == "excluded"]
        self.assertEqual(unchanged["reasons"], ["unchanged_image"])
        missing = {row["tendency_id"]: row for row in initial["tendencies"]}["example-unavailable"]
        self.assertEqual(missing["candidate_count"], 0)
        self.assertIn("source_finding_absent", missing["zero_result_reasons"])
        self.assertTrue(missing["original_text"])

    def test_authentic_wrong_target_pixels_override_generation_flags(self):
        source = next(ENGINEERING.glob("rounds/4f*/manifest.json"))
        with TemporaryDirectory() as directory:
            target = Path(directory) / "round"
            copytree(source.parent, target)
            manifest_path = target / "manifest.json"
            manifest = load(manifest_path)
            row = next(item for item in manifest["candidates"] if item["material_id"] == "engine-01")
            candidate_path = target / row["candidate"]["slice"]["path"]
            source_path = target / row["original"]["slice"]["path"]
            with np.load(candidate_path, allow_pickle=False) as file:
                arrays = {key: file[key] for key in file.files}
            with np.load(source_path, allow_pickle=False) as original:
                other = original["lesion_labels"] == 2
                arrays["image"][other] = original["image"][other] + 1
                arrays["lesion_labels"][other] = 0
            np.savez_compressed(candidate_path, **arrays)
            row["candidate"]["slice"]["sha256"] = sha256(candidate_path.read_bytes()).hexdigest()
            row["candidate"]["content_sha256"] = array_digest(arrays["image"], arrays["lesion_labels"])
            row["qualification"] = {"quantitative": "pass", "independent_review": "pass"}
            save(manifest_path, manifest)
            screen = screen_round(manifest_path)
            assessed = next(item for item in screen["reviews"] if item["candidate_id"] == row["candidate_id"])
            self.assertEqual(assessed["status"], "excluded")
            self.assertIn("other_lesion_changed", assessed["reasons"])
            self.assertIn("protected_region_changed", assessed["reasons"])
            self.assertGreater(assessed["facts"]["outside_allowed_image_pixels"], 0)
            with candidate_path.open("ab") as file:
                file.write(b"changed after the digest was written")
            with self.assertRaisesRegex(ScreeningError, "asset digest mismatch"):
                screen_round(manifest_path)


@unittest.skipUnless(which("node"), "T2's official T4 reader requires Node")
class BoundFindingTests(unittest.TestCase):
    def test_preflight_mode_and_asset_binding(self):
        bundle = FINDINGS / "inputs/t2-preflight.json"
        view = read_preflight(bundle)
        self.assertEqual(view["consumer"], "T4")
        self.assertTrue(view["engineeringOnly"])
        self.assertEqual(view["binding"], read_t2_handoff(bundle)["binding"])
        with self.assertRaisesRegex(ScreeningError, "handoff_binding_mismatch"):
            read_preflight(bundle, expected_binding={"task_id": "unrelated-task"})
        with self.assertRaisesRegex(ScreeningError, "handoff_purpose_mismatch"):
            read_t2_handoff(bundle, purpose="dispatch")

    def test_compound_range_pass_does_not_replace_bound_qualitative_evidence(self):
        path = round_manifest(FINDINGS / "compound")
        pending = screen_round(path)
        row, = pending["reviews"]
        self.assertEqual(row["status"], "pending_review")
        self.assertEqual(row["facts"]["rule_checks"][0]["status"], "pass")
        wrong = independent_fixture(path, margin="absent")
        failed, = screen_round(path, observations=wrong)["reviews"]
        self.assertEqual(failed["status"], "excluded")
        self.assertIn("candidate_clear_margin_failed", failed["reasons"])
        corrected = independent_fixture(path)
        accepted = screen_round(path, observations=corrected, previous_report=pending)
        review, = accepted["reviews"]
        self.assertEqual(review["status"], "passed")
        prior, = review["history"]
        self.assertEqual(prior["status"], "pending_review")
        self.assertEqual(prior["review_binding"], review["review_binding"])
        self.assertEqual(review["facts"]["verified_tendency_matches"], [{"tendency_id": row["tendency_id"],
                         "tendency_version": row["tendency_version"], "status": "pass"}])
        self.assertTrue(review["facts"]["verified_tendency_text"])

    def test_definite_absence_uncertainty_and_neighbor_abnormality_are_distinct(self):
        path = round_manifest(FINDINGS / "compound")
        observations = independent_fixture(path)
        for concept, value, status, reason in (
            ("spiculation", "present", "excluded", "candidate_spiculation_failed"),
            ("lobulation", "absent", "excluded", "candidate_lobulation_failed"),
            ("clear_margin", "unreadable", "pending_review", "candidate_clear_margin_unverified"),
        ):
            with self.subTest(concept=concept):
                changed = deepcopy(observations)
                changed["observations"][0]["concepts"][concept]["candidate"] = value
                row, = screen_round(path, observations=changed)["reviews"]
                self.assertEqual(row["status"], status)
                self.assertIn(reason, row["reasons"])
        review, = screen_round(path, observations=independent_fixture(path, neighbor="fail"))["reviews"]
        self.assertEqual(review["status"], "excluded")
        self.assertIn("neighboring_structure_abnormality", review["reasons"])

    def test_observation_cannot_be_borrowed_across_old_lesion_asset_and_revision(self):
        path = round_manifest(FINDINGS / "compound")
        observations = independent_fixture(path)
        for name in ("lesion_id", "candidate_sha256", "rules_version"):
            with self.subTest(field=name):
                changed = deepcopy(observations)
                changed["observations"][0][name] = "from-another-image"
                with self.assertRaisesRegex(ScreeningError, "differs from candidate, lesion, asset or rule binding"):
                    screen_round(path, observations=changed)
        with self.assertRaisesRegex(ScreeningError, "outside the screened round"):
            screen_round(round_manifest(FINDINGS / "preserve"), observations=observations)

    def test_cross_tendency_distribution_checks_candidate_observation(self):
        path = round_manifest(FINDINGS / "compound")
        primary = independent_fixture(path)
        report = screen_round(path)
        extra_tendency = next(item for item in report["tendencies"] if "未见毛刺，可能分叶" in item["original_text"]
                              and item["candidate_count"] == 0)
        evidence = deepcopy(primary["observations"][0])
        evidence["tendency_id"] = extra_tendency["tendency_id"]
        evidence["whole_statement"].update(original_text=extra_tendency["original_text"], adopted_text=extra_tendency["adopted_text"], source="fail")
        primary["observations"].append(evidence)
        review, = screen_round(path, observations=primary)["reviews"]
        membership = {item["tendency_id"]: item["status"] for item in review["facts"]["verified_tendency_matches"]}
        self.assertEqual(membership[extra_tendency["tendency_id"]], "pass")
        evidence["whole_statement"]["candidate"] = "needs_review"
        review, = screen_round(path, observations=primary)["reviews"]
        membership = {item["tendency_id"]: item["status"] for item in review["facts"]["verified_tendency_matches"]}
        self.assertEqual(membership[extra_tendency["tendency_id"]], "needs_review")

    def test_caption_measurement_is_checked_on_each_image(self):
        path = round_manifest(FINDINGS / "compound")
        with TemporaryDirectory() as root:
            copied = Path(root) / "round"
            copytree(path.parent, copied)
            manifest_path = copied / "manifest.json"
            manifest = load(manifest_path)
            source_text = "同一目标最大轴位长径为 16.50 mm。"
            manifest["candidates"][0]["original"]["description"] = source_text
            save(manifest_path, manifest)
            observations = independent_fixture(manifest_path)
            evidence = observations["observations"][0]
            observation = {"scope": "single_axial_slice", "status": "unchanged", "basis": "工程配文测试输入。",
                           "original_text": source_text, "candidate_text": source_text}
            evidence["caption_fragments"] = [observation]
            review, = screen_round(manifest_path, observations=observations)["reviews"]
            self.assertEqual(review["status"], "passed")
            self.assertEqual(review["facts"]["verified_caption_fragments"], [])
            self.assertEqual(review["facts"]["caption_measurement_disagreements"], 1)
            observation.update(status="changed", candidate_text="同一目标最大轴位长径为 18.31 mm。")
            review, = screen_round(manifest_path, observations=observations)["reviews"]
            self.assertEqual(review["facts"]["verified_caption_fragments"], [observation])


if __name__ == "__main__":
    unittest.main()
