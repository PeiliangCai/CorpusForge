"""Run T3 applicability controls on the paired MSD Task10_Colon slices."""

from argparse import ArgumentParser
from copy import deepcopy
from math import isclose
from os.path import relpath
from pathlib import Path

import numpy as np

from region_augmentation.__main__ import main
from region_augmentation.io import InputError, file_digest, load_json, write_json
from region_augmentation.materials import load_materials
from region_augmentation.rules import load_example_rules
from region_augmentation.verify import independent_diameter_mm


COHORT = Path(__file__).resolve().parents[1] / "evidence" / "msd-colon-cohort"
DIAMETER_ID = "example-size"
LOCATION_ID = "example-ascending-colon"
LOCATION_BASIS = (
    "提供的 MSD Task10_Colon 材料含肿瘤轮廓，缺少结肠分段标签和同一病灶位于升结肠的可核查定位记录。"
    "需补充结肠分段标注或有出处的同一病灶定位复核记录。"
)


def applicability_rules(bounds):
    interval_text = f"{bounds[0]}–{bounds[1]} 毫米"
    examples = (
        ("diameter-control", DIAMETER_ID, f"将该轴位 CT 层上已有标注的同一肿瘤最大轴位长径调整到 {interval_text}。"),
        ("location-unverified", LOCATION_ID, f"仅在原标注或来源记录证实同一肿瘤位于升结肠时，将其最大轴位长径调整到 {interval_text}。"),
    )
    for name, tendency_id, text in examples:
        yield name, {
            "schema_version": "t3-example-rules-1",
            "task_id": f"msd-colon-applicability-{name}",
            "target_count": 1,
            "candidate_limit": 1,
            "tendencies": [{
                "id": tendency_id, "original_text": text, "interval_mm": bounds,
                "source": {"kind": "engineering_example", "example_id": tendency_id,
                           "reference": "RegionAugmentationEngine/code/examples/run_msd_applicability.py::applicability_rules"},
            }],
        }


def _link(path, root):
    return relpath(path.resolve(), root)


def _material(manifest, output):
    materials, _ = load_materials(manifest)
    if len(materials) != 1:
        raise InputError(f"{manifest}: expected one MSD axial slice")
    material = materials[0]
    source = material.provenance
    slice_info = source.get("slice", {}) if isinstance(source, dict) else {}
    if (not isinstance(slice_info, dict) or slice_info.get("sha256") != material.data.sha256
            or type(slice_info.get("axial_index_zero_based")) is not int or not source.get("case_id")):
        raise InputError(f"{manifest}: expected an MSD case and matching slice digest in the provenance")
    record = deepcopy(material.record)
    slice_path = manifest.parent / record["slice"]
    record["slice"] = _link(slice_path, output)
    evidence = {
        "material_id": material.id, "case_id": source["case_id"],
        "axial_index_zero_based": slice_info["axial_index_zero_based"],
        "annotation_scope": "single_axial_slice",
        "annotated_pixels": int(np.count_nonzero(material.data.labels)),
        "manifest": {"path": _link(manifest, output), "sha256": file_digest(manifest)},
        "slice": {"path": record["slice"], "sha256": material.data.sha256},
    }
    if isinstance(record["provenance"], str):
        source_path = manifest.parent / record["provenance"]
        record["provenance"] = _link(source_path, output)
        evidence["provenance"] = {"path": record["provenance"], "sha256": file_digest(source_path)}
    for lesion in record["lesions"]:
        lesion["findings"][LOCATION_ID] = {"status": "unverified", "basis": LOCATION_BASIS}
    return material, record, evidence


def _write_input(path, document):
    if path.exists():
        if load_json(path) != document:
            raise InputError(f"{path}: replay input differs from the recorded one; use a new output directory")
    else:
        write_json(path, document)


def _call(*arguments):
    if main([str(argument) for argument in arguments]):
        raise InputError(f"T3 applicability {arguments[0]} failed")


def _batch(output, name, rules):
    batch_dir = output / name
    rules_path = batch_dir / "rules.json"
    _write_input(rules_path, rules)
    _call("batch", "--materials", output / "materials.json", "--example-rules", rules_path,
          "--out", batch_dir, "--batch-id", rules["task_id"], "--round-id", "initial", "--count", 1,
          "--method", "mscea", "--seed", 11, "--budget", 60, "--population", 10, "--alpha", 0.001953125, "--top-k", 1)
    _call("status", "--out", batch_dir)
    status_path = batch_dir / "status.json"
    status = load_json(status_path)
    manifest_path = batch_dir / status["rounds"][0]["details"]["manifest"]
    readback_path = batch_dir / "readback.json"
    _call("verify", "--manifest", manifest_path, "--out", readback_path)
    paths = {key: _link(path, output) for key, path in (("manifest", manifest_path), ("status", status_path),
                                                      ("readback", readback_path), ("rules", rules_path))}
    return paths, load_json(manifest_path), status, load_json(readback_path)


def run(annotated_path, control_path, output):
    output = output.resolve()
    if any(output.is_relative_to(source.resolve().parent) for source in (annotated_path, control_path)):
        raise InputError("choose an output directory outside the input material directories")
    annotated, annotated_record, annotated_evidence = _material(annotated_path, output)
    control, control_record, control_evidence = _material(control_path, output)
    if (annotated_evidence["case_id"] != control_evidence["case_id"] or control.lesions
            or annotated_evidence["axial_index_zero_based"] == control_evidence["axial_index_zero_based"]):
        raise InputError("expected an annotated slice and a separate zero-annotation axial slice from one case")
    target = next((lesion for lesion in annotated.lesions
                   if lesion.findings.get(DIAMETER_ID, {}).get("status") == "present"), None)
    if target is None:
        raise InputError("the annotated slice requires a localized source finding for the diameter control")
    baseline = independent_diameter_mm(annotated.data.labels == target.label, annotated.data.spacing_mm)
    source_rules_path = annotated_path.parent / "rules.json"
    source_rules = load_example_rules(source_rules_path)
    diameter_rule = next((tendency for tendency in source_rules.tendencies if tendency.id == DIAMETER_ID), None)
    if diameter_rule is None:
        raise InputError(f"{source_rules_path}: the annotated slice requires the cohort diameter interval")
    bounds = list(diameter_rule.interval_mm)
    if bounds[0] <= baseline <= bounds[1]:
        raise InputError("the annotated control diameter must start outside the cohort interval")
    _write_input(output / "materials.json", {"schema_version": "t3-materials-1", "materials": [annotated_record, control_record]})

    examples = dict(applicability_rules(bounds))
    diameter_paths, diameter, diameter_status, diameter_readback = _batch(output, "diameter-control", examples["diameter-control"])
    examined = diameter_readback["assessments"]
    size_skips = [(row["material_id"], row["reasons"]) for row in diameter_readback.get("generation_skipped", [])]
    if (len(diameter["runs"]) != 1 or not diameter["runs"][0]["evaluations"]
            or diameter["runs"][0]["material_id"] != annotated.id or diameter["runs"][0]["lesion_id"] != target.id
            or diameter["runs"][0]["baseline"]["measurement_satisfies_interval"]
            or not isclose(diameter["runs"][0]["baseline"]["diameter_mm"], baseline, rel_tol=0, abs_tol=1e-10)
            or size_skips != [(control.id, ["source_lesion_missing"])]):
        raise InputError("the diameter control requires a search from the outside-range annotation and one no-annotation skip")
    trial = diameter["runs"][0]

    location_paths, location, location_status, location_readback = _batch(
        output, "location-unverified", examples["location-unverified"],
    )
    skips = {row["material_id"]: row for row in location_readback.get("generation_skipped", [])}
    if (location_status["generated_candidate_count"] or location_status["stop_reason"] != "material_unavailable"
            or location["runs"] or set(skips) != {annotated.id, control.id}
            or skips[annotated.id]["reasons"] != ["source_finding_unverified"]
            or skips[control.id]["reasons"] != ["source_lesion_missing"]
            or any(row["status"] != "unverified" or row["basis"] != LOCATION_BASIS
                   for row in skips[annotated.id]["source_findings"])):
        raise InputError("location-unverified control requires a zero-candidate batch with the original evidence gap")

    summary = {
        "schema_version": "t3-msd-applicability-1", "engineering_only": True,
        "source_slices": [annotated_evidence, control_evidence],
        "diameter_control": {
            **diameter_paths, "tendency_id": DIAMETER_ID, "source_diameter_mm": baseline, "target_interval_mm": bounds,
            "target_interval_source": {"path": _link(source_rules_path, output), "sha256": file_digest(source_rules_path)},
            "search": {"material_id": annotated.id, "method": trial["method"], "seed": trial["seed"],
                       "evaluations": trial["evaluations"], "reason": trial.get("reason")},
            "candidate_count": diameter_status["generated_candidate_count"],
            "changed_candidate_count": diameter_status["changed_candidate_count"], "assessments": examined,
            "no_annotation_material_id": control.id, "no_annotation_reason": "source_lesion_missing",
        },
        "location_unverified": {**location_paths, **location_status["tendencies"][0],
                                "stop_reason": location_status["stop_reason"]},
        "clinical_review": "pending_independent_review",
    }
    destination = output / "applicability.json"
    write_json(destination, summary)
    return destination


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--annotated-materials", type=Path, default=COHORT / "cases/colon_207/input/materials.json")
    parser.add_argument("--control-materials", type=Path, default=COHORT / "control/input/materials.json")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(run(args.annotated_materials, args.control_materials, args.out))
    except (ValueError, OSError) as error:
        parser.exit(2, f"{error}\n")
