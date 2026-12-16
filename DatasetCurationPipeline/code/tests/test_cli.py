"""Test the public T4 commands with repository T2 and T3 handoffs."""

import json
from pathlib import Path
from shutil import copytree
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


CODE = Path(__file__).resolve().parents[1]
T3 = CODE.parents[1] / "RegionAugmentationEngine/code/evidence"
COLON_219 = T3 / "msd-colon-219/comparison/manifest.json"
COLON_215 = T3 / "msd-colon-cohort/cases/colon_215/comparison/manifest.json"


def _run(*args):
    return subprocess.run([sys.executable, "-m", "dataset_curation", *map(str, args)], cwd=CODE,
                          encoding="utf-8", capture_output=True, check=False)


class CommandLineTests(unittest.TestCase):
    def test_official_reader_binds_preflight_to_task(self):
        preflight = T3 / "functional-stage/findings/inputs/t2-preflight.json"
        with TemporaryDirectory() as directory:
            outside = Path(directory)
            expected = outside / "binding.json"
            task_id = json.loads(preflight.read_text(encoding="utf-8"))["binding"]["task_id"]
            expected.write_text(json.dumps({"task_id": task_id}), encoding="utf-8")
            result = _run("read-t2", "--t2-handoff", preflight, "--expected-binding", expected)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["consumer"], "T4")
            self.assertFalse(report["generationReady"])
            expected.write_text(json.dumps({"task_id": "another-task"}), encoding="utf-8")
            result = _run("read-t2", "--t2-handoff", preflight, "--expected-binding", expected)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("handoff_binding_mismatch", result.stderr)

    def test_batch_status_must_bind_to_manifest(self):
        batch = T3 / "engineering-2026-11-24/batch"
        status = json.loads((batch / "status.json").read_text(encoding="utf-8"))
        round_record = status["rounds"][0]
        manifest = batch / round_record["details"]["manifest"]
        with TemporaryDirectory() as directory:
            output = Path(directory) / "screen.json"
            status_path = Path(directory) / "status.json"
            status_path.write_text(json.dumps(status), encoding="utf-8")
            args = ("screen", "--manifest", manifest, "--out", output, "--t3-status", status_path)
            result = _run(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            screened = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(screened["round_number"], round_record["round_number"])
            self.assertEqual(screened["batch_material_available"], round_record["material_available"])
            output.unlink()
            round_record["details"]["manifest_sha256"] = "0" * 64
            status_path.write_text(json.dumps(status), encoding="utf-8")
            result = _run(*args)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("manifest digest", result.stderr)
            self.assertFalse(output.exists())

    def test_reports_the_current_publication_and_detects_changed_caption(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "shared"
            archives = []
            for index, manifest in enumerate((COLON_219, COLON_215)):
                result = _run("curate", "--manifest", manifest, "--state", root / f"task-{index}.sqlite", "--out", output)
                self.assertEqual(result.returncode, 0, result.stderr)
                archive = Path(result.stdout.strip())
                self.assertTrue(archive.is_file())
                archives.append(archive)
            self.assertEqual(archives[0], output / "delivery.zip")
            self.assertNotEqual(*archives)
            copied = root / "copied"
            copytree(archives[1].parent / "deliverable", copied)
            result = _run("read-delivery", "--bundle", copied)
            self.assertEqual(result.returncode, 0, result.stderr)
            records = json.loads(result.stdout)
            self.assertEqual(records["manifest"]["task_id"], json.loads(COLON_215.read_text(encoding="utf-8"))["task_id"])
            caption = copied / records["pairs"][0]["caption_path"]
            with caption.open("a", encoding="utf-8") as handle:
                handle.write("corrupted\n")
            result = _run("read-delivery", "--bundle", copied)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("checksum or size", result.stderr)


if __name__ == "__main__":
    unittest.main()
