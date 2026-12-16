"""Prepare controlled observations for the engineering acceptance cases."""

from pathlib import Path
from shutil import copyfile, copytree

import numpy as np
from scipy.ndimage import binary_dilation, binary_erosion, gaussian_filter

from region_augmentation.io import file_digest, load_json, write_json
from region_augmentation.pipeline import _changes, _content_digest, _overlay


SCOPED_FRAGMENT = "该轴位切片图像左半区见标注病灶。"
OLD_MEASURE = "目标病灶最大轴位长径为 16.5 mm。"
OUTSIDE_FRAGMENT = "另一个层面见其他病灶。"
REUSED_FRAGMENT = "该轴位切片见标注病灶。"


def _observation(row, **findings):
    return {
        "candidate_id": row["candidate_id"], "lesion_id": row["lesion"]["id"],
        "source_sha256": row["original"]["slice"]["sha256"],
        "candidate_sha256": row["candidate"]["slice"]["sha256"],
        "tendency_id": row["tendency_id"], "rules_version": row["binding"]["rules_version"],
        "reviewer": {"kind": "validated_method", "id": "t4-controlled-fixture-check",
                     "reference": "examples/fixtures.py 的工程数据构造与数组核对"},
        **findings,
    }


def _write_observations(path, observations):
    write_json(path, {"schema_version": "t4-independent-observations-1", "observations": observations})
    return path


def _slice(root, artifact):
    with np.load(root / artifact["path"], allow_pickle=False) as data:
        return {name: data[name] for name in data.files}


def _contrast(image, target):
    row_edges = np.abs(image[1:] - image[:-1])[target[1:] != target[:-1]]
    col_edges = np.abs(image[:, 1:] - image[:, :-1])[target[:, 1:] != target[:, :-1]]
    return float(np.median(np.concatenate((row_edges, col_edges))))


def _ellipse_and_boundary(slice_data, label):
    target = slice_data["lesion_labels"] == label
    points = np.argwhere(target)
    centered = np.indices(target.shape).transpose(1, 2, 0) - points.mean(axis=0)
    precision = np.linalg.inv(np.cov(points, rowvar=False, bias=True))
    ellipse = np.einsum("...i,ij,...j->...", centered, precision, centered) <= 4
    iou = float(np.count_nonzero(ellipse & target) / np.count_nonzero(ellipse | target))
    return {"ellipse_iou": iou, "median_boundary_contrast": _contrast(slice_data["image"], target)}


def make_ellipse_observations(manifest_path, output):
    observations, measurements = [], []
    for row in load_json(manifest_path)["candidates"]:
        source, candidate = (_ellipse_and_boundary(_slice(manifest_path.parent, row[side]["slice"]), row["lesion"][key])
                             for side, key in (("original", "source_label"), ("candidate", "candidate_label")))
        if any(value["ellipse_iou"] < 0.8 or value["median_boundary_contrast"] < 25 for value in (source, candidate)):
            raise RuntimeError(f"the ellipse fixture does not meet the confirmed synthetic criteria: {source}, {candidate}")
        measurements.append({"candidate_id": row["candidate_id"], "source": source, "candidate": candidate})
        ellipse_basis = f"同一标签与拟合椭圆的交并比为 {source['ellipse_iou']:.3f} / {candidate['ellipse_iou']:.3f}。"
        edge_basis = (f"同窗所用合成原始强度的标注边缘差中位数为 {source['median_boundary_contrast']:.2f} / "
                      f"{candidate['median_boundary_contrast']:.2f}。")
        tendency = row["tendency"]
        observations.append(_observation(row,
            whole_statement={"original_text": tendency["original_text"], "adopted_text": tendency["adopted_text"],
                             "source": "pass", "candidate": "pass", "basis": ellipse_basis + edge_basis,
                             "candidate_text": tendency["adopted_text"]},
            concepts={name: {"source": "present", "candidate": "present", "basis": basis}
                      for name, basis in (("oval_shape", ellipse_basis), ("clear_margin", edge_basis))},
            applicability={"status": "pass", "basis": "只核对原图和候选上同一合成轴位切片的对应病灶标签。"},
        ))
    return _write_observations(output, observations), measurements


def make_blurred_boundary(original_manifest, output):
    """Create a known boundary-negative control while retaining valid numeric labels."""
    copytree(original_manifest.parent, output)
    manifest_path = output / "manifest.json"
    manifest = load_json(manifest_path)
    row, = manifest["candidates"]
    source = _slice(output, row["original"]["slice"])
    candidate = _slice(output, row["candidate"]["slice"])
    region = _slice(output, row["allowed_region"])
    old_target = source["lesion_labels"] == row["lesion"]["source_label"]
    target = candidate["lesion_labels"] == row["lesion"]["candidate_label"]
    band = binary_dilation(target, iterations=3) & ~binary_erosion(target, iterations=3)
    band &= region["allowed_mask"] & ~region["protected_mask"]
    image = candidate["image"]
    image[band] = gaussian_filter(image, sigma=3)[band]
    contrast = {"source": _contrast(source["image"], old_target), "blurred_candidate": _contrast(image, target)}
    if not contrast["blurred_candidate"] < contrast["source"] / 2:
        raise RuntimeError("the engineered boundary does not have the intended lower edge contrast")
    slice_path = output / row["candidate"]["slice"]["path"]
    overlay_path = output / row["candidate"]["overlay"]["path"]
    np.savez_compressed(slice_path, **candidate)
    _overlay(overlay_path, image, candidate["lesion_labels"], row["lesion"]["candidate_label"], row["display_window"])
    row["candidate"]["slice"]["sha256"] = file_digest(slice_path)
    row["candidate"]["overlay"]["sha256"] = file_digest(overlay_path)
    row["candidate"]["content_sha256"] = _content_digest(image, candidate["lesion_labels"])
    row["changes"].update(_changes(source["image"], old_target, image, target,
                                   region["allowed_mask"], region["protected_mask"]))
    write_json(manifest_path, manifest)
    tendency = row["tendency"]
    basis = (f"工程对照在候选的许可带内主动模糊同一标注轮廓。"
             f"同窗的标注边缘相邻灰度差中位数由 {contrast['source']:.2f} 降至 {contrast['blurred_candidate']:.2f}。")
    observation = _observation(
        row, whole_statement={"original_text": tendency["original_text"], "adopted_text": tendency["adopted_text"],
                              "source": "pass", "candidate": "fail", "basis": basis},
        concepts={"clear_margin": {"source": "present", "candidate": "absent", "basis": basis}},
        applicability={"status": "pass", "basis": "原图和候选都是目标位于图像左半区的合成轴位 CT 切片。"},
    )
    return manifest_path, _write_observations(output / "observations.json", [observation]), contrast


def make_wrong_lesion(original_manifest, output):
    copytree(original_manifest.parent, output)
    path = output / "manifest.json"
    manifest = load_json(path)
    manifest["candidates"][0]["lesion"]["candidate_label"] = 2
    write_json(path, manifest)
    return path


def make_caption_inputs(original, output):
    output.mkdir(parents=True)
    rules = load_json(original / "rules.json")
    rules["task_id"] = "t4-a04-a05-synthetic"
    materials = load_json(original / "materials.json")
    descriptions = {"engine-01": SCOPED_FRAGMENT + OLD_MEASURE + OUTSIDE_FRAGMENT, "engine-02": REUSED_FRAGMENT}
    for row in materials["materials"]:
        copyfile(original / row["slice"], output / row["slice"])
        row["original_description"] = descriptions.get(row["id"])
    write_json(output / "materials.json", materials)
    write_json(output / "rules.json", rules)


def _fragment(text, *, basis, updated=None):
    return {"scope": "single_axial_slice", "status": "changed" if updated else "unchanged", "original_text": text,
            "candidate_text": updated or text, "basis": basis}


def make_caption_observations(manifest_path, screened, out):
    candidates = {row["candidate_id"]: row for row in load_json(manifest_path)["candidates"]}
    observations = []
    for review in screened["reviews"]:
        facts = review["facts"]
        row = candidates[review["candidate_id"]]
        if not facts.get("same_lesion") or facts.get("unchanged_image"):
            continue
        if row["material_id"] == "engine-01":
            for side, name in (("original", "source_label"), ("candidate", "candidate_label")):
                labels = _slice(manifest_path.parent, row[side]["slice"])["lesion_labels"]
                if np.argwhere(labels == row["lesion"][name])[:, 1].mean() >= labels.shape[1] / 2:
                    raise RuntimeError("the caption target does not lie in the image's left half")
            if facts["source_diameter_mm"] != 16.5 or not facts["diameter_delta_mm"]:
                raise RuntimeError("the caption measurement control has changed")
            value = f"{facts['candidate_diameter_mm']:.2f}".rstrip("0").rstrip(".")
            fragments = [
                _fragment(SCOPED_FRAGMENT, basis="原片和候选的对应病灶标签质心均位于图像左半区。"),
                _fragment(OLD_MEASURE, updated=f"目标病灶最大轴位长径为 {value} mm。",
                          basis="按原片及候选的同一轮廓，以毫米复测最大轴位长径。"),
            ]
        elif row["material_id"] == "engine-02":
            fragments = [_fragment(REUSED_FRAGMENT, basis="原片和候选的同一标注病灶均在交付的轴位切片。")]
        else:
            continue
        observations.append(_observation(row, caption_fragments=fragments))
    return _write_observations(out, observations)
