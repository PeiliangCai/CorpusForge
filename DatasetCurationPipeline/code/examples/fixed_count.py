"""Run the A05 fixed count case with T3-generated, controlled engineering slices."""

from copy import deepcopy
from pathlib import Path

import numpy as np

from dataset_curation import _T3_CODE
from region_augmentation.io import load_json, write_json


_INPUT = Path(_T3_CODE) / "evidence/engineering-2026-11-24/inputs"
_ROUNDS = (("initial", 100, 80), ("supplement", 30, 18))
_BATCH_ID = "t4-a05-fixed-count"


def _make_inputs(root):
    root.mkdir(parents=True)
    template = load_json(_INPUT / "materials.json")["materials"][0]
    tendency = load_json(_INPUT / "rules.json")["tendencies"][0]
    with np.load(_INPUT / template["slice"], allow_pickle=False) as source:
        arrays = {name: source[name] for name in source.files}
    materials, tendencies = [], []
    for name, count, changed in _ROUNDS:
        tendency_id = f"count-{name}-size"
        tendencies.append({**tendency, "id": tendency_id})
        for index in range(count):
            material = deepcopy(template)
            reference = f"{name}-{index + 1:03}"
            material.update(id=reference, slice=f"{reference}.npz", original_description=None)
            material["lesions"][0]["findings"] = {tendency_id: {"status": "present", "basis": "工程模板的同一轮廓。"}}
            material["lesions"][1]["findings"] = {}
            materials.append(material)
            image = arrays["image"].copy()
            # Distinct sources differ at one corner outside the deformation region.
            image[0, 0] += len(materials) / 128
            # The last cases in each round put the original at the interval midpoint.
            spacing = arrays["spacing_mm"] * (1 if index < changed else 18.3 / 16.5)
            np.savez_compressed(root / material["slice"], **{**arrays, "image": image, "spacing_mm": spacing})
    materials_path = root / "materials.json"
    rules_path = root / "rules.json"
    write_json(materials_path, {"schema_version": "t3-materials-1", "materials": materials})
    write_json(rules_path, {"schema_version": "t3-example-rules-1", "task_id": _BATCH_ID,
                            "target_count": 100, "candidate_limit": 130, "tendencies": tendencies})
    return materials_path, rules_path


def run_fixed_count(output, *, t3, t4):
    materials, rules = _make_inputs(output / "inputs")
    batch = output / "t3"
    status_path = batch / "status.json"
    state = output / "t4.sqlite"
    common = ("--materials", materials, "--example-rules", rules, "--out", batch, "--batch-id", _BATCH_ID,
              "--method", "mhoa", "--seed", 11, "--budget", 10, "--population", 10, "--top-k", 1)
    observations, directive = [], None
    for index, (name, count, selected) in enumerate(_ROUNDS, 1):
        # The exercise uses predetermined input cohorts. T3 receives T4's actual selections and requested size.
        if directive is not None:
            if (directive["round_id"], directive["requested_candidate_count"]) != (name, count):
                raise RuntimeError("the fixed count supplement request differs from the exercise")
            count = directive["requested_candidate_count"]
        manifest = t3("batch", *common, "--round-id", name, "--tendency-id", f"count-{name}-size", "--count", count)
        published = output / name
        planned = ("--next-round-id", "supplement", "--requested-candidate-count", 30) if index == 1 else ()
        t4("curate", "--manifest", manifest, "--t3-status", status_path, "--out", published, "--state", state, *planned)
        feedback = published / "feedback.json"
        directive = load_json(feedback).get("replenishment")
        t3("feedback", "--out", batch, "--round-id", name, "--input", feedback)
        round_status = load_json(status_path)["rounds"][-1]
        measured = (round_status["generated_candidate_count"], round_status["selected_count"],
                    round_status["unchanged_candidate_count"])
        if measured != (count, selected, count - selected):
            raise RuntimeError(f"A05 {name} measured candidate, selected and unchanged counts were {measured}")
        observations.append({"round_id": name, "candidates": measured[0], "selected": measured[1], "unchanged": measured[2]})
    status = load_json(status_path)
    final = {key: status[key] for key in ("generated_candidate_count", "selected_count", "missing_count",
                                          "remaining_candidate_limit", "stop_reason")}
    if (list(final.values()) != [130, 98, 2, 0, "candidate_limit_reached"] or directive is not None):
        raise RuntimeError(f"A05 final totals or stop reason differed from the exercise: {final}")
    report_path = output / "delivery-readback.json"
    t4("read-delivery", "--bundle", output / "supplement/delivery.zip", "--out", report_path)
    if len(load_json(report_path)["pairs"]) != final["selected_count"]:
        raise RuntimeError("the fixed count package does not reproduce the selected total")
    return {"rounds": observations, "final": final, "delivery_readback_pairs": final["selected_count"]}
