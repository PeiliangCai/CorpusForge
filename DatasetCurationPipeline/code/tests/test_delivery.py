import copy
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from unittest import TestCase

from dataset_curation.captions import make_caption
from dataset_curation.delivery import curate_round, read_delivery, read_pair
from dataset_curation.delivery_export import identity


class DeliveryTests(TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.file("original.npz", b"original CT fixture")
        self.binding = {"task_id": "task", "config_id": "config", "config_revision": 1, "rules_version": "rules-1"}

    def file(self, name, contents):
        path = self.root / name
        path.write_bytes(contents)
        return {"path": str(path), "sha256": sha256(contents).hexdigest()}

    def review(self, identifier, status="passed", tendency="diameter", matches=(), description=None):
        candidate = self.file(f"{identifier}.npz", f"candidate image {identifier}".encode())
        return {
            "candidate_id": identifier, "tendency_id": tendency, "status": status,
            "reasons": [] if status == "passed" else [f"fixture_{status}"],
            "generation_binding": self.binding, "review_binding": self.binding,
            "facts": {"same_lesion": True, "measurement_scope": "single_axial_slice", "source_diameter_mm": 12,
                      "candidate_diameter_mm": 15.125, "candidate_area_mm2": 41.74,
                      "verified_tendency_matches": [{"tendency_id": group, "tendency_version": f"{group}-1", "status": outcome}
                                                    for group, outcome in matches]},
            "original": {"description": description, "provenance": {"case_id": "training-patient"}},
            "candidate": {"content_sha256": candidate["sha256"]}, "lesion": {"id": "target"},
            "assets": {"original_slice": self.source, "candidate_slice": candidate},
        }

    def report(self, reviews, *, batch="batch", round_id="initial", number=1, target=3, limit=8,
               available=True, tendencies=None, engineering=True):
        return {
            "task_id": "task", "batch_id": batch, "round_id": round_id, "round_number": number,
            "binding": self.binding, "review_binding": self.binding, "engineering_only": engineering,
            "target_count": target, "candidate_limit": limit, "materials_digest": "material",
            "reading_output": "图文对", "batch_material_available": available,
            "tendencies": tendencies if tendencies is not None else [{"tendency_id": "diameter", "tendency_version": "diameter-1"}],
            "reviews": reviews,
        }

    def submit(self, report, output, *, ledger="ledger.sqlite", **options):
        return curate_round(report, state_path=self.root / ledger, output_dir=self.root / output, **options)

    def test_confirmed_100_target_130_cap_two_rounds_and_other_task(self):
        first_rows = [self.review(f"first-{index:03}", "passed" if index < 80 else "pending_review") for index in range(100)]
        first = self.report(first_rows, target=100, limit=130)
        first_result = self.submit(first, "round-1", requested_candidate_count=30)
        self.assertEqual(first_result["summary"]["selected_count"], 80)
        self.assertEqual(first_result["feedback"]["replenishment"]["requested_candidate_count"], 30)
        first_feedback = first_result["feedback"]
        successor = first_feedback["replenishment"]["round_id"]
        second_rows = [self.review(f"second-{index:03}", "passed" if index < 18 else "excluded") for index in range(30)]
        second = self.report(second_rows, round_id=successor, number=2, target=100, limit=130)
        second["parent_round_id"] = "initial"
        second["replenishment"] = {"parent_feedback_sha256": identity({key: value for key, value in first_feedback.items()
                                                                       if key != "replenishment"})}
        result = self.submit(second, "round-2")
        summary = result["summary"]
        self.assertEqual((summary["generated_candidate_count"], summary["selected_count"], summary["missing_count"],
                          summary["remaining_candidate_limit"], summary["stop_reason"]), (130, 98, 2, 0, "candidate_limit_reached"))
        self.assertEqual(len(result["feedback"]["selected"]), 18)
        self.assertNotIn("replenishment", result["feedback"])
        self.assertEqual(len(read_delivery(result["archive_path"])["pairs"]), 98)
        self.assertEqual(self.submit(second, "round-2")["feedback"], result["feedback"])
        self.assertEqual(self.submit(first, "round-1", requested_candidate_count=30)["summary"]["selected_count"], 80)

        other = self.submit(self.report([self.review("different")], batch="another", target=1, limit=7), "other")
        self.assertEqual((other["summary"]["selected_count"], other["summary"]["remaining_candidate_limit"]), (1, 6))
        self.assertEqual(other["summary"]["stop_reason"], "target_reached")

    def test_unique_pairs_same_round_and_across_rounds(self):
        first, duplicate = self.review("a"), self.review("b")
        duplicate["candidate"]["content_sha256"] = first["candidate"]["content_sha256"]
        result = self.submit(self.report([duplicate, first]), "first")
        self.assertEqual([row["candidate_id"] for row in result["pairs"]], ["a"])
        self.assertEqual(result["reviews"]["rounds"][0]["reviews"][0]["selection_reason"], "duplicate_pair")
        copy_of_pair = self.review("other")
        copy_of_pair["candidate"]["content_sha256"] = first["candidate"]["content_sha256"]
        next_round = self.report([copy_of_pair, self.review("changed")], round_id="second", number=2)
        cumulative = self.submit(next_round, "second")
        self.assertEqual(cumulative["summary"]["generated_candidate_count"], 4)
        self.assertEqual(cumulative["summary"]["selected_count"], 2)
        self.assertEqual(len(cumulative["feedback"]["selected"]), 1)

    def test_round_identity_limits_and_failed_asset_leave_count_unchanged(self):
        row = self.review("a")
        report = self.report([row], target=3, limit=4)
        image = Path(row["assets"]["candidate_slice"]["path"])
        original = image.read_bytes()
        image.write_bytes(b"different after screening")
        with self.assertRaisesRegex(ValueError, "changed since screening"):
            self.submit(report, "first")
        image.write_bytes(original)
        self.submit(report, "first")
        with self.assertRaisesRegex(ValueError, "different T3 candidate manifest"):
            self.submit(self.report([self.review("b")], target=3, limit=4), "first")
        with self.assertRaisesRegex(ValueError, "already recorded"):
            self.submit(self.report([row], round_id="second", number=2, target=3, limit=4), "second")
        late = [self.review(f"later-{index}") for index in range(4)]
        with self.assertRaisesRegex(ValueError, "candidate_limit"):
            self.submit(self.report(late, round_id="second", number=2, target=3, limit=4), "second")
        with self.assertRaisesRegex(ValueError, "different task, rules"):
            self.submit(self.report([], target=2, limit=4), "different-target")

    def test_no_assets_or_evidence_and_no_material_have_distinct_receipts(self):
        no_caption = self.review("unconfirmed-note")
        no_caption["facts"] = {"same_lesion": True, "measurement_scope": "single_axial_slice"}
        no_slice = self.review("unconfirmed-image")
        no_slice["assets"] = {}
        initial = self.submit(self.report([no_caption, no_slice], available=None), "unknown")
        self.assertFalse(initial["pairs"])
        self.assertIsNone(initial["summary"]["batch_material_available"])
        self.assertIn("replenishment", initial["feedback"])
        self.assertIn("no_verified_slice_caption", initial["summary"]["shortfall_reasons"])
        self.assertIn("verified_slice_asset_missing", initial["summary"]["shortfall_reasons"])
        zero = self.submit(self.report([], batch="no-source", available=False), "no-source")
        self.assertEqual(zero["summary"]["stop_reason"], "material_unavailable")
        self.assertEqual(zero["summary"]["tendencies"][0]["zero_result_reasons"], ["no_candidates_generated"])
        self.assertEqual(zero["feedback"]["selected"], [])
        self.assertNotIn("replenishment", zero["feedback"])

    def test_distribution_selects_feasible_overlap_and_distinguishes_uncertain(self):
        groups = "ABCD"
        tendencies = [{"tendency_id": group, "tendency_version": f"{group}-1", "rules": [
            {"id": f"share-{group}", "kind": "batch_share", "targetShare": 0.5, "comparator": "ge"},
        ]} for group in groups]

        def review(identifier, positives):
            return self.review(identifier, tendency="A", matches=[(group, "pass" if group in positives else "fail") for group in groups])

        rows = [review("a", "AB"), review("b", "AC"), review("c", "BD")]
        selected = self.submit(self.report(rows, target=2, tendencies=tendencies), "overlap")
        self.assertEqual([row["candidate_id"] for row in selected["pairs"]], ["b", "c"])
        self.assertEqual([row["status"] for row in selected["summary"]["distribution"]], ["met"] * 4)
        unknown = self.review("d", tendency="A", matches=[("A", "fail"), ("B", "pass")])
        explicit_fail = self.review("e", tendency="A", matches=[("A", "fail"), ("C", "fail")])
        unmet = self.submit(self.report([unknown, explicit_fail], batch="unmet", target=2, tendencies=tendencies), "unmet")
        actual = {row["tendency_id"]: row for row in unmet["summary"]["distribution"]}
        self.assertEqual(actual["A"]["numerator"], 0)
        self.assertEqual(actual["A"]["denominator"], 2)
        self.assertEqual(actual["A"]["status"], "unmet")
        self.assertEqual(actual["C"]["status"], "pending_review")
        self.assertEqual(actual["C"]["unresolved_membership_count"], 1)
        zero = self.submit(self.report([], batch="zero", available=False, tendencies=tendencies), "zero")
        self.assertEqual(zero["summary"]["distribution"][0]["status"], "undefined")
        self.assertIsNone(zero["summary"]["distribution"][0]["verified_share"])

    def test_rule_gap_does_not_block_safe_tendency_replenishment(self):
        tendencies = [{"tendency_id": name, "tendency_version": f"{name}-1"} for name in ("safe", "affected")]
        rows = [self.review("a", tendency="safe"), self.review("b", "rule_gap", tendency="affected")]
        report = self.report(rows, tendencies=tendencies)
        report["rule_feedback"] = [{"tendency_id": "affected", "candidate_id": "b", "original_text": "需补约束。"}]
        result = self.submit(report, "mixed")
        self.assertTrue(result["summary"]["rule_review_required"])
        self.assertEqual(result["summary"]["affected_tendency_ids"], ["affected"])
        request = result["feedback"]["replenishment"]
        self.assertEqual(request["groups"], [{"tendency_id": "safe", "tendency_version": "safe-1", "requested_candidate_count": 2}])
        self.assertEqual(sum(row["requested_candidate_count"] for row in request["groups"]), request["requested_candidate_count"])
        second = self.report([self.review("c", tendency="safe")], round_id=request["round_id"], number=2, tendencies=tendencies)
        continued = self.submit(second, "mixed-2")
        self.assertEqual(continued["summary"]["selected_count"], 2)
        self.assertEqual(continued["rule_feedback"][0]["candidate_id"], "b")

    def test_versioned_review_and_post_acknowledgement_evidence_never_rewrite_feedback(self):
        original = self.report([self.review("a", "pending_review")])
        original["upstream_feedback_received"] = False
        first = self.submit(original, "first")
        self.assertEqual(first["feedback"]["selected"], [])

        def supplement(report, *, rules=None):
            changed = copy.deepcopy(report)
            row = changed["reviews"][0]
            row["history"] = [{key: row[key] for key in ("status", "reasons", "facts", "review_binding")}]
            row["status"], row["reasons"] = "passed", []
            if rules:
                changed["review_binding"] = row["review_binding"] = {**self.binding, "rules_version": rules}
            return changed

        newer = supplement(original, rules="rules-2")
        revised = self.submit(newer, "first")
        self.assertEqual(revised["summary"]["review_only_reason"], "review_binding_changed")
        self.assertIsNone(revised["feedback"])
        self.assertEqual(revised["summary"]["selected_count"], 1)
        self.assertEqual(revised["pairs"][0]["generation_binding"], self.binding)
        self.assertEqual(revised["pairs"][0]["review_binding"]["rules_version"], "rules-2")
        self.assertTrue(first["feedback_path"].is_file())
        self.assertEqual(json.loads(first["feedback_path"].read_text()), first["feedback"])

        acknowledged = copy.deepcopy(original)
        acknowledged["upstream_feedback_received"] = True
        self.assertEqual(self.submit(acknowledged, "first")["feedback"], first["feedback"])
        late = self.submit(supplement(original), "late")
        self.assertEqual(late["summary"]["review_only_reason"], "upstream_feedback_committed")
        self.assertEqual(late["summary"]["upstream_receipt_selection_count"], 0)
        self.assertIsNone(late["feedback"])

        open_batch = copy.deepcopy(original)
        open_batch["batch_id"] = "open-batch"
        self.submit(open_batch, "open")
        changed = supplement(open_batch)
        changed["upstream_feedback_received"] = None
        audit = self.submit(changed, "audit")
        self.assertEqual(audit["summary"]["review_only_reason"], "upstream_feedback_state_unverified")
        changed["upstream_feedback_received"] = False
        adopted = self.submit(changed, "adopted")
        self.assertEqual(len(adopted["feedback"]["selected"]), 1)
        successor = adopted["feedback"]["replenishment"]["round_id"]
        second = self.report([self.review("b")], batch="open-batch", round_id=successor, number=2)
        self.assertEqual(self.submit(second, "open-2")["summary"]["selected_count"], 2)

    def test_portable_archive_and_directory_readback_recover_without_original_tree(self):
        report = self.report([self.review("a", description="未核实的原报告。")], target=1)
        rules = self.file("rules.json", b'{"fixture":true}')
        report["rule_source"] = rules
        report["reviews"][0]["review_rule_source"] = rules
        report["reviews"][0]["history"] = [{"review_rule_source": rules}]
        result = self.submit(report, "publish")
        relocated_dir = self.root / "copy"
        relocated_zip = self.root / "other-place.zip"
        shutil.copytree(result["bundle_dir"], relocated_dir)
        shutil.copyfile(result["archive_path"], relocated_zip)
        pair_id = result["pairs"][0]["pair_id"]
        pair = read_pair(relocated_dir, pair_id)
        self.assertEqual(pair["image"], b"candidate image a")
        self.assertEqual(pair["pair"]["image_input"]["array"], "image")
        self.assertEqual(pair["pair"]["annotation"]["array"], "lesion_labels")
        self.assertEqual(pair["pair"]["original"]["provenance"]["case_id"], "training-patient")
        self.assertEqual(read_pair(relocated_zip, pair_id), pair)
        review = read_delivery(relocated_zip)["reviews"]["rounds"][0]["reviews"][0]
        self.assertEqual(review["review_rule_source"]["path"], f"assets/{rules['sha256']}.json")
        self.assertEqual(review["history"][0]["review_rule_source"], review["review_rule_source"])
        self.assertNotIn("未核实", pair["text"])
        Path(self.source["path"]).unlink()
        Path(report["reviews"][0]["assets"]["candidate_slice"]["path"]).unlink()
        result["archive_path"].unlink()
        result["feedback_path"].unlink()
        recovered = self.submit(report, "publish")
        self.assertEqual(recovered["archive_path"].read_bytes(), relocated_zip.read_bytes())
        self.assertEqual(recovered["feedback"], result["feedback"])
        (relocated_dir / pair["pair"]["caption_path"]).write_text("changed")
        with self.assertRaisesRegex(ValueError, "checksum"):
            read_delivery(relocated_dir)

    def test_two_writers_replaying_same_round_have_one_selection(self):
        report = self.report([self.review("same")], target=1)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(lambda _: self.submit(report, "concurrent"), range(2))
        self.assertEqual(first["feedback"], second["feedback"])
        self.assertEqual(first["summary"]["selected_count"], 1)

    def test_caption_reuses_updates_and_crops_only_verified_axial_facts(self):
        text = "病灶最大轴位长径约 12 mm。边界可能较清楚。肝右叶另见异常。"
        row = self.review("a", description=text)
        facts = row["facts"]
        facts["verified_caption_fragments"] = [{
            "scope": "single_axial_slice", "status": "changed", "basis": "同灶独立复测",
            "original_text": "病灶最大轴位长径约 12 mm", "candidate_text": "病灶最大轴位长径约 15.125 mm",
        }, {"scope": "single_axial_slice", "status": "unchanged", "basis": "独立判读",
            "original_text": "边界可能较清楚", "candidate_text": "边界可能较清楚"}]
        measured = make_caption(row, "measurement")
        self.assertEqual(measured["method"], "cropped_and_updated_original")
        self.assertEqual(measured["text"], "病灶最大轴位长径约 15.125 mm。边界可能较清楚。")
        self.assertEqual(measured["measurements"]["max_axial_diameter"]["unit"], "mm")
        row["original"]["description"] = "边界可能较清楚。"
        self.assertEqual(make_caption(row, "short")["method"], "reused_original")
        self.assertEqual(make_caption(row, "short")["text"], "边界可能较清楚。")
        row["original"]["description"] = None
        self.assertEqual(make_caption(row, "short")["method"], "verified_measurement")
        facts["measurement_scope"] = "whole_volume"
        self.assertIsNone(make_caption(row, "short"))

    def test_caption_rejects_contradictory_numbers_wrong_units_and_partial_negation(self):
        row = self.review("wrong-numeric", description="病灶最大轴位长径约 12 mm。未见毛刺。")
        facts = row["facts"]
        old_measurement = "病灶最大轴位长径约 12 mm"

        def fragment(source, candidate, status="changed"):
            return {"scope": "single_axial_slice", "basis": "同张切片独立审阅", "status": status,
                    "original_text": source, "candidate_text": candidate}

        bad_measurement = "caption_measurement_disagrees_with_review"
        for claim, status, reason in (
            ("病灶最大轴位长径约 90 mm", "changed", bad_measurement),
            (old_measurement, "unchanged", bad_measurement),
            ("病灶最大轴位长径约 15.125 mm²", "changed", "caption_measurement_unit_inconsistent"),
            ("病灶最大轴位长径约 15.125 px", "changed", "caption_measurement_syntax_unsupported"),
            ("病灶最大轴位长径约 15.125 cm", "changed", bad_measurement),
            ("病灶全层体积约 90 mL", "changed", "caption_measurement_syntax_unsupported"),
        ):
            for caption_format in ("short", "measurement"):
                with self.subTest(claim=claim, caption_format=caption_format):
                    facts["verified_caption_fragments"] = [fragment(old_measurement, claim, status),
                                                          fragment("见毛刺", "见毛刺", "unchanged")]
                    caption = make_caption(row, caption_format)
                    self.assertEqual(caption["method"], "verified_measurement")
                    self.assertEqual(caption["text"], "目标病灶最大轴位长径约为 15.12 mm。")
                    self.assertEqual(caption["omitted_claim_reasons"], [reason, "caption_fragment_does_not_bound_complete_claim"])

        facts["verified_caption_fragments"] = []
        facts["verified_tendency_text"] = "病灶最大轴位长径小于 15 mm，边界清楚。"
        caption = make_caption(row, "short")
        self.assertEqual(caption["method"], "verified_measurement")
        self.assertEqual(caption["omitted_claim_reasons"], [bad_measurement])
        facts["verified_tendency_text"] = "病灶最大轴位长径不小于 15 mm。标注面积约 41.7 mm²。"
        self.assertEqual(make_caption(row, "short")["method"], "verified_tendency")

        facts["verified_tendency_text"] = None
        facts["verified_caption_fragments"] = [fragment(old_measurement, "病灶最大轴位长径约 1.51 cm"),
                                              fragment("未见毛刺", "未见毛刺", "unchanged")]
        caption = make_caption(row, "measurement")
        self.assertEqual(caption["method"], "updated_original")
        self.assertEqual(caption["text"], "病灶最大轴位长径约 1.51 cm。未见毛刺。")
        self.assertEqual(caption["measurements"]["max_axial_diameter"]["value"], 15.125)

        row["original"]["description"] = "若完成增强扫描，未见毛刺。"
        facts["verified_caption_fragments"] = [fragment("未见毛刺", "未见毛刺", "unchanged")]
        self.assertEqual(make_caption(row, "short")["method"], "verified_measurement")

    def test_comparison_never_returns_feedback_and_formal_format_is_authoritative(self):
        report = self.report([self.review("a"), self.review("b")], batch=None, round_id=None, number=None, target=1, limit=1)
        short = self.submit(report, "comparison")
        measured = self.submit(report, "comparison-measurement", ledger="comparison-measurement.sqlite", caption_format="measurement")
        self.assertIsNone(short["feedback"])
        self.assertIsNone(short["summary"]["remaining_candidate_limit"])
        self.assertEqual(read_pair(short["archive_path"], short["pairs"][0]["pair_id"])["image"],
                         read_pair(measured["archive_path"], measured["pairs"][0]["pair_id"])["image"])
        self.assertEqual(measured["pairs"][0]["caption"]["format"], "measurement")
        report = self.report([self.review("formal")], engineering=False, target=1)
        with self.assertRaisesRegex(ValueError, "confirmed reading_output"):
            self.submit(report, "formal", caption_format="measurement")
        report["reading_output"] = "完整多部位放射科报告"
        with self.assertRaisesRegex(ValueError, "unsupported formal"):
            self.submit(report, "formal")
        report["reading_output"] = "测量字段"
        formal = self.submit(report, "formal")
        self.assertIs(formal["feedback"]["simulated_t4"], False)
        self.assertNotIn("simulation_note", formal["feedback"])
