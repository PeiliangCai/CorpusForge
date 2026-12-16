"""Read back the fixed MSD axial experiment and draw a four-panel CT comparison.

Run `python -m examples.audit_msd_colon` from the T3 code directory after
the comparison and CLI readback have generated their manifests.
"""

from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage
from scipy.spatial.distance import cdist

from region_augmentation.io import canonical_digest, write_json

DEFAULT_EVIDENCE = Path(__file__).resolve().parents[1] / "evidence" / "msd-colon-219"
SOURCE_COLOR = (81, 227, 230)
CANDIDATE_COLOR = (255, 179, 93)
DIAMETER_COLOR = (255, 255, 255)
PROTECTED_COLOR = (216, 157, 250)
PREVIEW_WINDOW = (-150, 250)


def _boundary(mask):
    return mask & ~ndimage.binary_erosion(mask)


def measure_diameter(mask, pixel_to_mm):
    """Exhaustively measure boundary-center pairs in physical coordinates."""
    if ndimage.label(mask, structure=np.ones((3, 3), dtype=bool))[1] != 1:
        raise ValueError("diameter requires a single connected lesion")
    points = np.argwhere(_boundary(mask))
    coordinates = points @ pixel_to_mm.T
    distances = cdist(coordinates, coordinates, metric="sqeuclidean")
    first, last = np.unravel_index(distances.argmax(), distances.shape)
    return math.sqrt(distances[first, last]), points[[first, last]], len(points)


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _digest(path):
    return sha256(path.read_bytes()).hexdigest()


def _artifact(root, record):
    path = (root / record["path"]).resolve()
    _check(path.is_relative_to(root) and path.is_file(), f"artifact path is missing or outside {root}: {path}")
    _check(_digest(path) == record["sha256"], f"artifact SHA-256 changed: {path}")
    return path


def _arrays(path):
    with np.load(path, allow_pickle=False) as data:
        return dict(data.items())


def _world_endpoints(points, affine, slice_index):
    return (points @ affine[:3, :2].T + affine[:3, 2] * slice_index + affine[:3, 3]).tolist()


def _changed_pixels(left, right):
    raw_dtype = np.dtype(("V", left.dtype.itemsize))
    return np.ascontiguousarray(left).view(raw_dtype) != np.ascontiguousarray(right).view(raw_dtype)


def _candidate(root, candidate, run, material, lesion, rule, binding, source, allowed, protected, baseline, affine,
               *, cohort):
    identity = candidate["candidate_id"]
    original_path = _artifact(root, candidate["original"]["slice"])
    valid_correspondence = (
        (candidate["material_id"], candidate["lesion"]["id"], candidate["tendency_id"]) ==
        (material["id"], lesion["id"], rule["id"]) and
        candidate["binding"] == binding and
        candidate["tendency"]["id"] == rule["id"] and candidate["tendency"]["original_text"] == rule["original_text"] and
        candidate["tendency"]["source"]["provenance"] == rule["source"] and
        (candidate["method"]["name"], candidate["method"]["seed"]) == (run["method"], run["seed"]) and
        candidate["method"]["parameters"] == run["parameters"] and
        candidate["method"]["evaluations"] == run["evaluations"] and
        canonical_digest({"run": run["run_id"], "positions": candidate["method"]["candidate_controls_rc"]}) == identity and
        candidate["lesion"]["source_label"] == candidate["lesion"]["candidate_label"] == lesion["label"] and
        candidate["original"]["sha256"] == source["sha256"] and original_path == source["archived_path"]
    )
    _artifact(root, candidate["original"]["overlay"])
    _artifact(root, candidate["candidate"]["overlay"])
    candidate_path = _artifact(root, candidate["candidate"]["slice"])
    result = _arrays(candidate_path)
    _check(
        all(result[field].shape == source[field].shape and result[field].dtype == source[field].dtype
            for field in ("image", "lesion_labels"))
        and np.array_equal(result["spacing_mm"], source["spacing_mm"])
        and np.array_equal(result["spacing_mm"], candidate["lesion"]["spacing_mm"])
        and np.isfinite(result["image"]).all(),
        f"{identity}: candidate differs in dimensions, precision or pixel spacing",
    )
    digest = sha256()
    for field in ("image", "lesion_labels"):
        array = result[field]
        digest.update(array.dtype.str.encode())
        digest.update(str(array.shape).encode())
        digest.update(array.tobytes())
    _check(digest.hexdigest() == candidate["candidate"]["content_sha256"], f"{identity}: array content digest disagrees")
    regions = _arrays(_artifact(root, candidate["allowed_region"]))
    region_masks_match = all(regions[field].dtype == bool and np.array_equal(regions[field], mask)
                             for field, mask in (("allowed_mask", allowed), ("protected_mask", protected)))
    source_labels, result_labels = source["lesion_labels"], result["lesion_labels"]
    target_label = lesion["label"]
    target = result_labels == target_label
    try:
        diameter, endpoints, contour_pixels = measure_diameter(target, affine[:3, :2])
    except ValueError:
        if not cohort:
            raise
        diameter, endpoints, contour_pixels = None, None, int(_boundary(target).sum())
    image_delta = _changed_pixels(source["image"], result["image"])
    label_delta = source_labels != result_labels
    changes = {
        "changed_image_pixels": int(image_delta.sum()),
        "changed_target_mask_pixels": int(np.count_nonzero((source_labels == target_label) != target)),
        "outside_allowed_image_pixels": int(np.count_nonzero(image_delta & ~allowed)),
        "outside_allowed_mask_pixels": int(np.count_nonzero(label_delta & ~allowed)),
        "protected_image_pixels": int(np.count_nonzero(image_delta & protected)),
        "target_overlap_protected_pixels": int(np.count_nonzero(target & protected)),
    }
    other_delta = int(np.count_nonzero(np.where(source_labels == target_label, 0, source_labels)
                                      != np.where(target, 0, result_labels)))
    unchanged = not image_delta.any() and not label_delta.any()
    interval = rule["interval_mm"]
    in_interval = diameter is not None and interval[0] <= diameter <= interval[1]
    diameter_matches = (
        diameter is not None and
        math.isclose(diameter, candidate["lesion"]["candidate_diameter_mm"], rel_tol=0, abs_tol=1e-9) and
        math.isclose(baseline, candidate["lesion"]["source_diameter_mm"], rel_tol=0, abs_tol=1e-9) and
        math.isclose(diameter - baseline, candidate["changes"]["long_diameter_delta_mm"], rel_tol=0, abs_tol=1e-9)
    )
    changes_match = (
        all(candidate["changes"][key] == value for key, value in changes.items()) and
        candidate["unchanged"] == unchanged and
        candidate["counts"] == {"candidates": 1, "changed_candidates": int(not unchanged)}
    )
    spatial_checks_pass = (
        region_masks_match and not other_delta and
        not any(changes[key] for key in ("outside_allowed_image_pixels", "outside_allowed_mask_pixels",
                                        "protected_image_pixels", "target_overlap_protected_pixels"))
    )
    checks = {
        "correspondence_matches": valid_correspondence,
        "target_has_single_component": diameter is not None,
        "passes_numeric_interval": in_interval,
        "recorded_diameter_matches": diameter_matches,
        "recorded_changes_match": changes_match,
        "area_masks_match": region_masks_match,
        "spatial_checks_pass": spatial_checks_pass,
    }
    failures = [key for key, passed in checks.items() if not passed]
    if not cohort:
        _check(not failures, f"{identity}: independent audit checks failed: {', '.join(failures)}")
    row = {
        "candidate_id": identity,
        "method": run["method"],
        "seed": run["seed"],
        "run_id": run["run_id"],
        "material_id": material["id"],
        "lesion_id": candidate["lesion"]["id"],
        "tendency_id": rule["id"],
        "original_slice": str(source["archived_path"].relative_to(root)),
        "candidate_slice": str(candidate_path.relative_to(root)),
        "candidate_diameter_mm": diameter,
        "diameter_delta_mm": diameter - baseline if diameter is not None else None,
        "endpoints_rc": endpoints.tolist() if endpoints is not None else None,
        "endpoints_ras_mm": _world_endpoints(endpoints, affine, source["slice_index"]) if endpoints is not None else None,
        **changes,
        "other_lesion_label_mismatch_pixels": other_delta,
        "same_image_and_labels": unchanged,
    }
    if cohort:
        target_pixels = int(target.sum())
        intersection_pixels = int(np.count_nonzero(source["target"] & target))
        row.update(checks, check_failures=failures, target_area_pixels=target_pixels,
                   target_area_mm2=float(target_pixels * np.prod(source["spacing_mm"])),
                   target_contour_pixels=contour_pixels,
                   target_mask_intersection_pixels=intersection_pixels,
                   target_contour_intersection_pixels=int(np.count_nonzero(_boundary(source["target"]) & _boundary(target))),
                   target_mask_dice=2 * intersection_pixels / (int(source["target"].sum()) + target_pixels),
                   protected_annotation_pixels=int(np.count_nonzero(label_delta & protected)),
                   candidate_array_sha256=digest.hexdigest(), candidate_archive_sha256=candidate["candidate"]["slice"]["sha256"])
    return row, result["image"], target


def _summaries(runs, candidates, methods, cli_summaries, *, cohort):
    summaries = {}
    for method in methods:
        trials = [run for run in runs if run["method"] == method]
        returned = [candidate for candidate in candidates if candidate["method"] == method]
        counts = Counter()
        rejection_reasons = Counter()
        for run in trials:
            counts.update(run.get("proposal_counts", {}))
            rejection_reasons.update(run.get("invalid_warp_reasons", {}))
        evaluated = counts["proposals"]
        feasible = {"numerator": counts["numeric_feasible"], "denominator": evaluated}
        produced = {"numerator": sum(run["candidate_count"] > 0 for run in trials), "denominator": len(trials)}
        abnormal = {"numerator": counts["non_target_abnormal"], "denominator": evaluated}
        original = {"numerator": sum(candidate["same_image_and_labels"] for candidate in returned),
                    "denominator": len(returned)}
        cli = cli_summaries[method]
        _check((feasible, produced, abnormal) ==
               (cli["numeric_feasibility_in_proposals"], cli["candidate_producing_runs"],
                cli["non_target_abnormal_proposals"]), f"{method}: aggregate counts disagree with the trial records")
        if not cohort:
            _check(original == cli["unchanged_candidate_images"], f"{method}: archived unchanged counts disagree")
        diameters = [candidate["candidate_diameter_mm"] for candidate in returned if candidate["candidate_diameter_mm"] is not None]
        summaries[method] = {
            "evaluations": evaluated,
            "interval_feasible_proposals": feasible,
            "geometrically_invalid_proposals": {"numerator": counts["invalid_warp"], "denominator": evaluated},
            "geometric_rejection_reasons": dict(rejection_reasons),
            "non_target_abnormal_proposals": abnormal,
            "measured_proposals_outside_interval": {"numerator": counts["target_interval_failed"], "denominator": evaluated},
            "identity_image_proposals": {"numerator": counts["unchanged_image"], "denominator": evaluated},
            "runs_with_returned_candidates": produced,
            "returned_candidates": len(returned),
            "unchanged_returned_candidates": original,
            "returned_candidate_diameter_range_mm": [min(diameters), max(diameters)] if diameters else None,
            "search_seconds": sum(run.get("search_seconds", 0.0) for run in trials),
            "elapsed_seconds": sum(run["elapsed_seconds"] for run in trials),
        }
    return summaries


def _font(size):
    try:
        return ImageFont.truetype("DejaVuSans.ttf", size)
    except OSError:
        return ImageFont.load_default(size=size)


def _preview(path, source, baseline, baseline_endpoints, summaries, interval, methods, seeds, selected):
    seed = max(seeds, key=lambda value: sum((method, value) in selected for method in methods))
    panels = [("Original", source["image"], None, baseline, baseline_endpoints)]
    displayed = {}
    union = source["target"] | source["protected"]
    for method in methods:
        choice = selected.get((method, seed))
        caption = "Hybrid" if method == "hybrid" else method.upper()
        if choice:
            record, image, target = choice
            union |= target
            panels.append((caption, image, target, record["candidate_diameter_mm"], record["endpoints_rc"]))
            displayed[method] = record["candidate_id"]
        else:
            panels.append((caption, None, None, None, None))
            displayed[method] = None

    positions = np.argwhere(union)
    row0, col0 = np.maximum(positions.min(axis=0) - 12, 0)
    row1, col1 = np.minimum(positions.max(axis=0) + 13, source["target"].shape)
    crop = np.s_[row0:row1, col0:col1]
    outline = _boundary(source["target"])[crop]
    protection_outline = _boundary(source["protected"])[crop]
    size, gap, border = 222, 13, 16
    canvas = Image.new("RGB", (4 * size + 3 * gap + 2 * border, 410), (16, 22, 30))
    draw = ImageDraw.Draw(canvas)
    ink, soft = (246, 247, 249), (191, 201, 212)
    title, heading, body, fine = (_font(value) for value in (24, 16, 14, 12))
    draw.text((border, 12), f"MSD {source['case_id']}  |  Axial slice {source['slice_index']}", fill=ink, font=title)
    draw.text((border, 45), f"Closed interval {interval[0]:.3f}–{interval[1]:.3f} mm  |  Displayed seed {seed}",
              fill=soft, font=body)
    scale = size / max(outline.shape)
    draw_size = (round(outline.shape[1] * scale), round(outline.shape[0] * scale))
    for index, (name, image, target, diameter, endpoints) in enumerate(panels):
        x = border + index * (size + gap)
        draw.text((x, 76), name, fill=ink, font=heading)
        y = 104
        draw.rectangle((x, y, x + size - 1, y + size - 1), fill=(31, 40, 51))
        if image is None:
            draw.text((x + 20, y + size // 2 - 8), "No returned candidate", fill=soft, font=body)
            continue
        low, high = PREVIEW_WINDOW
        display = np.rint(np.clip((image[crop] - low) / (high - low), 0, 1) * 255).astype(np.uint8)
        pixels = np.repeat(display[:, :, None], 3, axis=2)
        pixels[outline] = SOURCE_COLOR
        pixels[protection_outline] = PROTECTED_COLOR
        if target is not None:
            pixels[_boundary(target)[crop]] = CANDIDATE_COLOR
        scaled = Image.fromarray(pixels).resize(draw_size, Image.Resampling.NEAREST)
        left, top = x + (size - draw_size[0]) // 2, y + (size - draw_size[1]) // 2
        canvas.paste(scaled, (left, top))
        line = [(left + (col - col0 + 0.5) * draw_size[0] / outline.shape[1],
                 top + (row - row0 + 0.5) * draw_size[1] / outline.shape[0]) for row, col in endpoints]
        draw.line(line, fill=(15, 18, 24), width=3)
        draw.line(line, fill=DIAMETER_COLOR, width=1)
        for end_x, end_y in line:
            draw.ellipse((end_x - 2, end_y - 2, end_x + 2, end_y + 2), fill=DIAMETER_COLOR)
        change = "" if target is None else f"  ({diameter - baseline:+.3f} mm)"
        draw.text((x, 336), f"{diameter:.3f} mm{change}", fill=ink, font=heading)

    x = border
    legend = [("Original contour", SOURCE_COLOR), ("Candidate contour", CANDIDATE_COLOR),
              ("Measured diameter", DIAMETER_COLOR)]
    if protection_outline.any():
        legend.append(("Protected contour", PROTECTED_COLOR))
    for text, color in legend:
        draw.line((x, 369, x + 17, 369), fill=color, width=2)
        draw.text((x + 24, 362), text, fill=soft, font=fine)
        x += 170
    if all(displayed.values()):
        figures = "First preregistered seed with returns from all methods"
    elif any(displayed.values()):
        figures = "First seed among those with the most returning methods"
    else:
        figures = "No returns across the preregistered seeds"
    draw.text((border, 386), f"{figures}. Statistics include all {sum(s['runs_with_returned_candidates']['denominator'] for s in summaries.values())} runs.",
              fill=soft, font=fine)
    draw.text((canvas.width - border, 386), "MSD data · CC BY-SA 4.0", anchor="ra", fill=soft, font=fine)
    canvas.save(path)
    return {"path": path.name, "seed": seed, "selection": figures, "candidate_ids": displayed,
            "display_window": list(PREVIEW_WINDOW), "crop_rc_half_open": [int(row0), int(row1), int(col0), int(col1)]}


def _source_target_summary(source, slice_record, lesion, contour_pixels):
    labels = source["lesion_labels"]
    native_components, count = ndimage.label(labels != 0, structure=np.ones((3, 3), dtype=bool))
    labels_present = sorted(set(np.unique(labels)) - {0})
    component_sizes = [int(np.count_nonzero(labels == value)) for value in labels_present]
    _check(count == len(labels_present) and all(len(np.unique(native_components[labels == value])) == 1
                                                for value in labels_present),
           "archived labels do not correspond one-to-one to the original annotation's 8-connected components")
    _check(slice_record["target_label"] == lesion["label"] and
           slice_record["protected_labels"] == [int(value) for value in labels_present if value != lesion["label"]] and
           slice_record["component_sizes_in_label_order"] == component_sizes and
           slice_record["annotated_pixels"] == sum(component_sizes),
           "original annotated component counts disagree with source provenance")
    target = source["target"]
    target_pixels = int(target.sum())
    expected_target = native_components == (1 + np.bincount(native_components.ravel())[1:].argmax())
    _check(np.array_equal(target, expected_target), "target differs from the first largest annotated component")
    _check(np.array_equal(source["protected"], (labels != 0) & ~target),
           "protection differs from the original non-target annotated components")
    rows, cols = np.nonzero(target)
    return {
        "label": lesion["label"],
        "foreground_pixels": target_pixels,
        "area_mm2": float(target_pixels * np.prod(source["spacing_mm"])),
        "contour_pixels": contour_pixels,
        "contour_definition": "Foreground pixels with at least one background four-neighbor, including beyond the grid.",
        "bounding_box_rc_half_open": [int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1],
        "component_sizes_in_label_order": component_sizes,
    }


def audit(evidence, *, cohort=False):
    input_dir, root = evidence / "input", (evidence / "comparison").resolve()
    provenance = _json(input_dir / "source.json")
    material, = _json(input_dir / "materials.json")["materials"]
    slice_record = provenance["slice"]
    lesion, = (row for row in material["lesions"] if row["label"] == slice_record["target_label"])
    rules = _json(input_dir / "rules.json")
    rule, = rules["tendencies"]
    plan = provenance["prespecified_comparison"]
    methods, seeds = plan["methods"], plan["seeds"]
    manifest = _json(root / "manifest.json")
    runs, candidates = manifest["runs"], manifest["candidates"]
    settings = {
        "budget": plan["evaluations_per_method_seed"],
        "population_size": plan["population_size"],
        "alpha": plan["mscea_hybrid_alpha"],
        "top_k": plan["top_k_per_method_seed"],
        "n_controls": plan["n_controls"],
        "max_displacement_px": plan["max_displacement_px_per_axis"],
        "margin_px": plan["margin_px"],
    }
    _check(
        manifest["task_id"] == rules["task_id"] and manifest["binding"]["task_id"] == rules["task_id"] and
        manifest["engineering_only"] is True and manifest["purpose"] == "independent_method_comparison" and
        manifest["trial_settings"] == {"methods": methods, "seeds": seeds, "settings": settings,
                                        "uses_batch_candidate_quota": False} and
        _artifact(root, manifest["rule_source"]).read_bytes() == (input_dir / "rules.json").read_bytes() and
        rule["interval_mm"] == plan["closed_interval_mm"],
        "comparison differs from the prespecified settings, task or archived tendency",
    )
    _check(
        len({run["run_id"] for run in runs}) == len(runs) and
        Counter((run["method"], run["seed"]) for run in runs) == Counter((m, s) for m in methods for s in seeds),
        "comparison must cover each planned method and seed exactly once",
    )
    _check(
        len({candidate["candidate_id"] for candidate in candidates}) == manifest["candidate_count"] == len(candidates),
        "manifest candidate total or candidate identities are inconsistent",
    )
    source_path = input_dir / material["slice"]
    source = _arrays(source_path)
    source["sha256"] = _digest(source_path)
    source["archived_path"] = None
    source["slice_index"] = slice_record["axial_index_zero_based"]
    source["case_id"] = provenance["case_id"]
    source["target"] = source["lesion_labels"] == lesion["label"]
    _check(source["sha256"] == slice_record["sha256"], "input slice differs from its provenance")
    protected = (source["lesion_labels"] != 0) & ~source["target"]
    protected |= np.asarray(source.get("protected_mask", False), dtype=bool)
    source["protected"] = protected
    margin_region = ndimage.binary_dilation(source["target"], structure=np.ones((3, 3), dtype=bool),
                                           iterations=settings["margin_px"])
    allowed = margin_region & ~protected
    allowed &= np.asarray(source.get("allowed_mask", True), dtype=bool)
    affine = np.asarray(slice_record["display_rck_to_ras_mm"])
    _check(affine.shape == (4, 4) and np.isfinite(affine).all(), "input requires a finite 4-by-4 RAS transform")
    in_plane = affine[:3, :2]
    _check(np.allclose(in_plane.T @ in_plane, np.diag(source["spacing_mm"] ** 2), rtol=1e-9, atol=1e-12),
           "source spacing or axis orthogonality differs from the physical transform")
    baseline, baseline_endpoints, contour_pixels = measure_diameter(source["target"], in_plane)
    interval = rule["interval_mm"]
    _check(
        math.isclose(baseline, provenance["baseline_measurement"]["diameter_mm"], rel_tol=0, abs_tol=1e-9)
        and not interval[0] <= baseline <= interval[1],
        "independent baseline differs from the source record or already meets the interval",
    )
    run_map = {}
    for run in runs:
        run_id = run["run_id"]
        _check(run["material_id"] == material["id"] and run["tendency_id"] == rule["id"]
               and run["lesion_id"] == lesion["id"] and run["interval_mm"] == interval and run["parameters"] == settings,
               f"{run_id}: source, target, tendency or settings disagree")
        run_map[run_id] = run
        if cohort and run.get("reason") == "invalid_source_geometry":
            _check(run["evaluations"] == run["candidate_count"] == run["changed_candidate_count"] == 0 and run.get("diagnostic"),
                   f"{run_id}: invalid source geometry should produce a diagnostic and consume no evaluations")
            continue
        counts = run["proposal_counts"]
        archived = _artifact(root, run["baseline"]["slice"])
        _check(run["baseline"]["slice"]["sha256"] == source["sha256"] and source["archived_path"] in (None, archived),
               f"{run_id}: archived original differs from the input slice or other runs")
        source["archived_path"] = archived
        expected_radius = None if run["method"] == "mhoa" else [plan["mscea_hybrid_initial_radius_px"]] * 2
        _check(
            run["initial_microscale_radius_rc"] == expected_radius
            and run["baseline"]["identity_comparison"] and not run["baseline"]["measurement_satisfies_interval"]
            and all(run["baseline"][key] == 0 for key in ("changed_image_pixels", "changed_target_mask_pixels"))
            and run["baseline"]["slice"]["sha256"] == source["sha256"]
            and math.isclose(run["baseline"]["diameter_mm"], baseline, rel_tol=0, abs_tol=1e-9)
            and all(type(value) is int and value >= 0 for value in counts.values())
            and counts["proposals"] == run["evaluations"] == settings["budget"]
            and counts["measured"] + counts["invalid_warp"] + counts["non_target_abnormal"] == counts["proposals"]
            and counts["target_interval_failed"] + counts["numeric_feasible"] == counts["measured"]
            and counts["unchanged_image"] <= counts["measured"]
            and sum(run["invalid_warp_reasons"].values()) == counts["invalid_warp"]
            and bool(run.get("reason")) == (run["candidate_count"] == 0)
            and 0 <= run["changed_candidate_count"] <= run["candidate_count"] <= min(settings["top_k"], counts["numeric_feasible"]),
            f"{run_id}: source, geometry rejection or proposal accounting disagrees",
        )

    results, previews = [], {}
    for candidate in candidates:
        _check(
            candidate["run_id"] in run_map and
            candidate["candidate"]["slice"]["path"] == f"assets/{candidate['candidate_id']}.npz",
            "candidate record differs from its parent run, binding or artifact name",
        )
        run = run_map[candidate["run_id"]]
        row, image, target = _candidate(root, candidate, run, material, lesion, rule, manifest["binding"],
                                        source, allowed, protected, baseline, affine, cohort=cohort)
        results.append(row)
        if not row.get("check_failures"):
            previews.setdefault((run["method"], run["seed"]), (row, image, target))
    for run in runs:
        returned = [result for result in results if result["run_id"] == run["run_id"]]
        _check(run["candidate_count"] == len(returned), f"{run['run_id']}: candidate files do not match run outputs")
        if not cohort:
            _check(run["changed_candidate_count"] == sum(not result["same_image_and_labels"] for result in returned),
                   f"{run['run_id']}: changed candidate files do not match run outputs")
    if not cohort:
        _check(manifest["changed_candidate_count"] == sum(not row["same_image_and_labels"] for row in results),
               "manifest changed-candidate total disagrees with archived arrays")
    readback_path = root / "readback.json"
    missing_readback = cohort and not readback_path.is_file()
    unpassed = []
    if not missing_readback:
        readback = _json(readback_path)
        _check(
            readback["reviewed_candidate_count"] == len(results) and
            len(readback["assessments"]) == len(results) and
            {row["candidate_id"] for row in readback["assessments"]} == {row["candidate_id"] for row in results} and
            readback["binding"] == manifest["binding"],
            "official CLI readback does not correspond to the same archived candidates and binding",
        )
        unpassed = [row["candidate_id"] for row in readback["assessments"]
                    if not all(row[key] for key in ("matches_generation_record", "passes_numeric_rules", "spatial_checks_pass"))]
    if not cohort:
        _check(not unpassed, "official CLI readback checks failed")
    summaries = _summaries(runs, results, methods, manifest["comparisons"], cohort=cohort)
    preview = _preview(evidence / "comparison.png", source, baseline, baseline_endpoints, summaries, interval, methods, seeds, previews)
    report = {
        "scope": "真实单片的工程几何回算。临床适用性及独立定性评估待验证。",
        "original_source": "input/source.json",
        "license": provenance["license"],
        "license_url": provenance["license_url"],
        "attribution": provenance["citation"],
        "source_registry": provenance["official_registry"],
        "derivative_modifications": "候选为同一二维切片在标注病灶邻域作 MLS 变形的派生数据。对照图显示局部裁剪和显示窗。",
        "manifest": "comparison/manifest.json",
        "manifest_sha256": _digest(root / "manifest.json"),
        "independent_measurement": "对标注边界的前景像素中心计算全部物理欧氏点对距离，坐标由切片到 RAS 的变换得到。",
        "raw_proposal_count_source": "试验分母及未落盘提案分类由 CLI 试验记录调和，返回候选读取逐像素证据独立验证。",
        "original_diameter_mm": baseline,
        "original_endpoints_rc": baseline_endpoints.tolist(),
        "original_endpoints_ras_mm": _world_endpoints(baseline_endpoints, affine, source["slice_index"]),
        "original_in_interval": False,
        "closed_interval_mm": interval,
        "allowed_pixels": int(allowed.sum()),
        "protected_pixels": int(protected.sum()),
        "trials": len(runs),
        "total_evaluations": sum(run["evaluations"] for run in runs),
        "returned_candidates": len(results),
        "methods": summaries,
        "candidates": results,
        "preview": preview,
    }
    if cohort:
        review_issues = []
        if missing_readback:
            review_issues.append("cli_readback_missing")
        if unpassed:
            review_issues.append("cli_readback_checks_failed")
        if any(row["check_failures"] for row in results):
            review_issues.append("independent_candidate_checks_failed")
        if manifest["changed_candidate_count"] != sum(not row["same_image_and_labels"] for row in results):
            review_issues.append("manifest_changed_candidate_count_disagrees")
        report.update(
            case_id=source["case_id"],
            axial_index_zero_based=source["slice_index"],
            source_pixels=int(source["target"].size),
            spacing_mm_rc=source["spacing_mm"].tolist(),
            source_target=_source_target_summary(source, slice_record, lesion, contour_pixels),
            protected_pixels_in_target_margin_before_exclusion=int(np.count_nonzero(protected & margin_region)),
            audit_status="failed" if review_issues else "passed",
            audit_failures=review_issues,
            cli_readback_failed_candidate_ids=unpassed,
            clinical_review_status="not_evaluated",
        )
    write_json(evidence / "audit.json", report)
    return len(results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, default=DEFAULT_EVIDENCE)
    args = parser.parse_args()
    verified = audit(args.evidence)
    print(f"Audited {verified} returned candidates in {args.evidence}")


if __name__ == "__main__":
    main()
