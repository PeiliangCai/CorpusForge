"""Create repeatable synthetic slices and a separate engineering-rule manifest."""

from argparse import ArgumentParser
from pathlib import Path

import numpy as np

from region_augmentation.io import atomic_output, write_json


def _finding(status, basis):
    return {"status": status, "basis": basis}


def _lesion(lesion_id, label, present):
    return {"id": lesion_id, "label": label,
            "findings": {key: _finding("present" if key in present else "absent", "合成切片构造时已逐灶指定。")
                         for key in ("example-widen", "example-preserve-size", "example-unavailable")}}


def make_engineering_inputs(output):
    output = Path(output)
    shape = (80, 104)
    yy, xx = np.indices(shape, dtype=np.float32)
    rng = np.random.default_rng(20261124)
    materials = []
    cases = [
        ("engine-01", (0.84, 0.75), [(36, 39, 8.5, 11, {"example-widen"}), (37, 61, 4.5, 5.5, set())]),
        ("engine-02", (0.92, 0.79), [(12, 18, 7.0, 9, {"example-preserve-size"})]),
        ("engine-03", (0.8, 0.8), []),
    ]
    for material_id, spacing, layout in cases:
        labels = np.zeros(shape, dtype=np.uint8)
        image = (-110 + 1.10 * xx + 0.55 * yy + 11 * np.sin(xx / 8) + rng.normal(0, 2.0, shape)).astype(np.float32)
        lesion_metadata = []
        for label, (cy, cx, ry, rx, findings) in enumerate(layout, 1):
            distance = ((yy - cy) / ry) ** 2 + ((xx - cx) / rx) ** 2
            inside = distance <= 1
            labels[inside] = label
            image[inside] += 95.0 - 15.0 * distance[inside]
            lesion_metadata.append(_lesion(f"{material_id}-lesion-{label}", label, findings))
        arrays = {"image": image, "lesion_labels": labels, "spacing_mm": np.array(spacing)}
        if material_id == "engine-01":
            arrays["protected_mask"] = (yy >= 38) & (yy <= 42) & (xx >= 54) & (xx <= 57)
            arrays["allowed_mask"] = (yy >= 16) & (yy <= 57) & (xx <= 62)
        with atomic_output(output / f"{material_id}.npz") as handle:
            np.savez_compressed(handle, **arrays)
        materials.append({"id": material_id, "slice": f"{material_id}.npz", "material_kind": "synthetic",
                          "scope": "single_axial_slice", "modality": "CT", "lesions": lesion_metadata,
                          "annotation_source": "合成影像构造时的二维轮廓标签",
                          "original_description": "合成轴位 CT 工程输入。", "display_window": [-125, 125]})
    rules = {
        "schema_version": "t3-example-rules-1", "task_id": "t3-engineering-2026-11-24",
        "target_count": 4, "candidate_limit": 7,
        "tendencies": [
            {"id": "example-widen", "original_text": "将合成切片中已有病灶的最大轴位长径调至 17.6 至 19.0 毫米。",
             "interval_mm": [17.6, 19.0]},
            {"id": "example-preserve-size", "original_text": "将合成切片中已有的第二类示例病灶最大轴位长径保持在 13.2 至 15.2 毫米。",
             "interval_mm": [13.2, 15.2]},
            {"id": "example-unavailable", "original_text": "在已有第三类合成示例病灶上获得 8 至 10 毫米的最大轴位长径。",
             "interval_mm": [8.0, 10.0]},
        ],
    }
    for row in rules["tendencies"]:
        row["source"] = {"kind": "engineering_example", "reference": "T3 合成切片与计数用例"}
    write_json(output / "materials.json", {"schema_version": "t3-materials-1", "materials": materials})
    write_json(output / "rules.json", rules)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    make_engineering_inputs(args.out)
