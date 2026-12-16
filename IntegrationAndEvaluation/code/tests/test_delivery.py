"""Exercise the official T4 publications and T5's cross-record checks."""

from hashlib import sha256
import json
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
import unittest

from IntegrationAndEvaluation.code import check_delivery as check


def revise_record(bundle, filename, change):
    """Write a coherent inventory for a deliberately inconsistent metadata fixture."""
    path = bundle / filename
    document = json.loads(path.read_bytes())
    change(document)
    encoded = json.dumps(document, ensure_ascii=False).encode("utf-8")
    path.write_bytes(encoded)
    manifest_path = bundle / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["files"][filename] = {"sha256": sha256(encoded).hexdigest(), "size": len(encoded)}
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")


class DeliveryCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        cls.archives = {label: archive for label, archive, _ in check.demo_bundles(Path(work.name))}
        cls.synthetic = cls.archives["synthetic_counting_control"].parent / "deliverable"

    def test_real_program_publications_reconcile_in_both_forms(self):
        tasks = set()
        for label, archive in self.archives.items():
            with self.subTest(example=label):
                report = check.check_delivery(archive)
                directory_report = check.check_delivery(archive.parent / "deliverable")
                self.assertEqual(directory_report, report)
                self.assertTrue(report["engineering_only"])
                self.assertGreater(report["generated_candidate_count"], 0)
                tasks.add((report["task_id"], report["binding"]["config_digest"]))
        self.assertEqual(len(tasks), 2)

        synthetic = check.check_delivery(self.synthetic)
        self.assertGreaterEqual(synthetic["selected_count"], 2)
        pairs = [row["pair"] for row in synthetic["rounds"][0]["candidates"] if row["selected"]]
        self.assertEqual(len(pairs), synthetic["selected_count"])
        self.assertTrue(all(row["candidate_array_readback"]["target_pixels"] > 0 for row in pairs))
        missing = next(row for row in synthetic["tendencies"] if row["tendency_id"] == "example-unavailable")
        self.assertEqual((missing["candidate_count"], missing["selected_count"]), (0, 0))
        self.assertTrue(missing["zero_result_reasons"])

    def test_wrong_pair_link_is_rejected_after_the_official_reader(self):
        def change_pair_link(reviews):
            kept = [row for row in reviews["rounds"][0]["reviews"] if row["selected"]]
            kept[0]["pair_id"] = kept[1]["pair_id"]

        with TemporaryDirectory() as temp:
            bundle = Path(temp) / "copied"
            copytree(self.synthetic, bundle)
            revise_record(bundle, "reviews.json", change_pair_link)
            self.assertTrue(check.read_delivery(bundle)["pairs"])
            with self.assertRaisesRegex(check.DeliveryError, "selected review differs on candidate_id"):
                check.check_delivery(bundle)

    def test_wrong_tendency_total_is_rejected_after_the_official_reader(self):
        def change_tally(summary):
            summary["tendencies"][0]["candidate_count"] += 1

        with TemporaryDirectory() as temp:
            bundle = Path(temp) / "copied"
            copytree(self.synthetic, bundle)
            revise_record(bundle, "summary.json", change_tally)
            self.assertTrue(check.read_delivery(bundle)["pairs"])
            with self.assertRaisesRegex(check.DeliveryError, "tendency totals or zero-result reasons"):
                check.check_delivery(bundle)

    def test_same_review_revision_cannot_identify_different_rules(self):
        def change_rules_version(reviews):
            reviews["rounds"][0]["reviews"][0]["review_binding"]["rules_version"] = "0" * 64

        with TemporaryDirectory() as temp:
            bundle = Path(temp) / "copied"
            copytree(self.synthetic, bundle)
            revise_record(bundle, "reviews.json", change_rules_version)
            with self.assertRaisesRegex(check.DeliveryError, "binding differs at the same config revision"):
                check.check_delivery(bundle)

    def test_wrong_image_and_annotation_pointers_fail_even_if_the_member_exists(self):
        def point_to_original(pairs):
            pairs[0]["image_input"]["path"] = pairs[0]["assets"]["original_slice"]["path"]

        def point_to_other_candidate(pairs):
            pairs[0]["annotation"]["path"] = pairs[1]["assets"]["candidate_slice"]["path"]

        for change, message in ((point_to_original, "image input does not refer to the candidate slice"),
                                (point_to_other_candidate, "annotation does not point to its candidate labels")):
            with self.subTest(change=change.__name__), TemporaryDirectory() as temp:
                bundle = Path(temp) / "copied"
                copytree(self.synthetic, bundle)
                revise_record(bundle, "pairs.json", change)
                with self.assertRaisesRegex(ValueError, message):
                    check.check_delivery(bundle)


if __name__ == "__main__":
    unittest.main()
