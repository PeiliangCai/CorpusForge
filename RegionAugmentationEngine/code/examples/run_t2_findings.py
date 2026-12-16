"""Exercise the ordinary T3 batch and verify commands with an official T2 fixture."""

from argparse import ArgumentParser
from pathlib import Path
from shutil import copyfile
import subprocess
import sys
from tempfile import TemporaryDirectory

from examples.make_engineering_inputs import make_engineering_inputs
from region_augmentation.io import load_json, write_json
from region_augmentation.rules import read_t2


CODE = Path(__file__).resolve().parents[1]
PRESENT_BASIS = (
    "合成切片左半区的标注 1 是轮廓清楚的椭圆体，构造时未放置放射毛刺。"
    "原始描述保留分叶的可能性。观察只用于工程样例。"
)
ABSENT_BASIS = "本参考约束的是右半区的标注 2。左半区符合记录的另一目标是标注 1。"


def make_finding_fixture(output, purpose="preflight", *, bind_slice_digest=True):
    output = Path(output)
    output.mkdir(parents=True)
    fixture_slice = output / "fixture-slice.npz"
    with TemporaryDirectory() as scratch:
        make_engineering_inputs(scratch)
        copyfile(Path(scratch) / "engine-01.npz", fixture_slice)
    bundle = output / f"t2-{purpose}.json"
    command = ["node", str(CODE / "examples/make_t2_findings.mjs"), str(bundle), purpose]
    if bind_slice_digest:
        command.append(str(fixture_slice))
    subprocess.run(command, cwd=CODE, check=True)
    view = read_t2(bundle, purpose=purpose)
    materials = []
    for ref in view["snapshot"]["confirmed_values"]["references"]:
        name = ref["id"]
        tendency_id, = ref["applicableTendencyIds"]
        first_lesion = {tendency_id: {"status": "present", "basis": PRESENT_BASIS}}
        second_lesion = {}
        if name == "source-absent":
            second_lesion[tendency_id] = {"status": "absent", "basis": ABSENT_BASIS}
        if name == "source-unverified":
            first_lesion = {}
        materials.append({
            "id": name, "slice": "fixture-slice.npz", "material_kind": "synthetic", "scope": "single_axial_slice",
            "modality": "CT", "original_description": "左、右半区各有一个轮廓标签的合成工程切片。",
            "provenance": {"kind": "synthetic_fixture", "generator": "examples.make_engineering_inputs:engine-01"},
            "annotation_source": "合成影像构造时的二维轮廓标签", "display_window": [-125, 125],
            "t2_reference": {"image_ref": ref["imageRef"], "annotation_ref": ref["annotationRef"], "cancer_type": ref["cancerType"]},
            "lesions": [{"id": "fixture-lesion-1", "label": 1, "findings": first_lesion},
                        {"id": "fixture-lesion-2", "label": 2, "findings": second_lesion}],
        })
    path = output / "materials.json"
    write_json(path, {"schema_version": "t3-materials-1", "materials": materials})
    return bundle, path


def _cli(*args):
    subprocess.run([sys.executable, "-m", "region_augmentation", *map(str, args)], cwd=CODE, check=True)


def run(output):
    output = Path(output).resolve()
    t2_bundle, materials = make_finding_fixture(output / "inputs")
    _cli("preflight", "--t2-handoff", t2_bundle, "--out", output / "t2-readback.json")
    view = read_t2(t2_bundle, purpose="preflight")
    summary = {"engineering_only": True, "binding": view["binding"], "cases": {}}
    for ref in view["snapshot"]["confirmed_values"]["references"]:
        name = ref["id"]
        tendency_id, = ref["applicableTendencyIds"]
        batch = output / name
        _cli("batch", "--t2-handoff", t2_bundle, "--t2-purpose", "preflight", "--materials", materials,
             "--reference-id", name, "--tendency-id", tendency_id, "--out", batch, "--batch-id", f"t3-findings-{name}",
             "--round-id", "initial", "--count", 1, "--method", "mscea", "--seed", 11, "--budget", 60, "--top-k", 1)
        status = load_json(batch / "status.json")
        path = batch / status["rounds"][0]["details"]["manifest"]
        _cli("verify", "--manifest", path, "--out", batch / "readback.json", "--feedback-out", batch / "simulated-feedback.json")
        manifest = load_json(path)
        reviewed = load_json(batch / "readback.json")
        summary["cases"][name] = {
            "manifest": str(path.relative_to(output)), "readback": str((batch / "readback.json").relative_to(output)),
            "tendency_id": tendency_id, "candidate_count": manifest["candidate_count"],
            "changed_candidate_count": manifest["changed_candidate_count"],
            "candidate_ids": [row["candidate_id"] for row in manifest["candidates"]],
            "skips": [row["reasons"] for row in manifest["skipped"]],
            "passes_numeric_rules": [row["passes_numeric_rules"] for row in reviewed["assessments"]],
            "simulated_selected_count": len(reviewed["feedback"]["selected"]),
        }
    write_json(output / "summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    run(parser.parse_args().out)
