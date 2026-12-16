"""Generate traceable candidates and compare methods under a shared evaluation budget."""

from collections import Counter
from dataclasses import asdict, dataclass
from hashlib import sha256
import math
from pathlib import Path
from time import perf_counter

import numpy as np
from PIL import Image

from .geometry import InvalidWarp, LocalWarp, long_diameter_mm
from .io import InputError, atomic_output, canonical_digest, file_digest, write_bytes
from .localization import archive_localized_source
from .materials import match
from .search import search


METHODS = ("mhoa", "mscea", "hybrid")
HANDOFF_SCHEMA = "t3-candidate-handoff-1"
SPACING_NEXT_ACTION = "supply_physical_pixel_spacing_metadata_or_skip"
_LOCAL_CONSTRAINTS = ["valid_local_warp", "unchanged_outside_allowed_region", "preserved_other_lesions"]
_INTERVAL_OBJECTIVE = {
    "maximize": "negative_absolute_distance_from_interval_midpoint_mm",
    "violation": "long_diameter_distance_outside_closed_interval_mm",
    "hard_constraints": _LOCAL_CONSTRAINTS,
}


@dataclass(frozen=True)
class Settings:
    budget: int = 60
    population_size: int = 10
    alpha: float | None = None
    top_k: int = 3
    n_controls: int = 8
    max_displacement_px: int = 3
    margin_px: int = 6

    def __post_init__(self):
        if self.budget < 1 or self.population_size < 1 or self.top_k < 1 or self.n_controls < 3:
            raise InputError("budget, population and top_k must be positive, with at least three controls")
        if ((self.alpha is not None and (not math.isfinite(self.alpha) or not 0 < self.alpha <= 1))
                or self.max_displacement_px < 1 or self.margin_px < 1):
            raise InputError("alpha must lie in (0, 1] and displacement and margin must be positive")


def select_matches(materials, rule_set, *, reference_id=None, tendency_id=None, lesion_id=None):
    if reference_id is not None and not any(material.id == reference_id for material in materials):
        raise InputError(f"unknown material id {reference_id}")
    if tendency_id is not None and not any(tendency.id == tendency_id for tendency in rule_set.tendencies):
        raise InputError(f"unknown tendency id {tendency_id}")
    rows = []
    skipped = []
    for tendency in rule_set.tendencies:
        if tendency_id is not None and tendency.id != tendency_id:
            continue
        selected_materials = [material for material in materials if reference_id is None or material.id == reference_id]
        if not selected_materials:
            skipped.append({"tendency_id": tendency.id, "material_id": None, "reasons": ["material_unavailable"]})
        for material in selected_materials:
            if material.localization and material.localization["status"] == "localized" and lesion_id is None:
                if tendency.references is None:
                    lesion_ids = [lesion.id for lesion in material.lesions]
                else:
                    lesion_ids = [rule_set.references.get(material.id, {}).get("lesionRef")]
            else:
                lesion_ids = [lesion_id]
            failed_findings = []
            reasons = []
            for target_id in lesion_ids:
                lesion, reasons = match(material, tendency, rule_set, target_id, failed_findings=failed_findings)
                if lesion is None and material.localization:
                    break
                if lesion is not None:
                    rows.append((material, tendency, lesion))
            if reasons:
                skip = {
                    "tendency_id": tendency.id, "material_id": material.id, "reasons": reasons,
                    "source_material": {"slice_sha256": material.data.sha256, "provenance": material.provenance,
                                        "annotation_source": material.record.get("annotation_source")},
                }
                if failed_findings:
                    skip["source_findings"] = failed_findings
                if material.localization:
                    skip["automatic_localization"] = material.localization
                    skip["next_action"] = "supply_independent_lesion_annotation_or_skip"
                if "source_spacing_missing" in reasons:
                    skip["next_action"] = SPACING_NEXT_ACTION
                skipped.append(skip)
    return rows, skipped


def _distance_to_range(diameter, bounds):
    lower, upper = bounds
    return max(lower - diameter, diameter - upper, 0.0)


def _objective(tendency):
    if tendency.blocked:
        return None
    if tendency.diameter_strengthening:
        return {
            "maximize": (_INTERVAL_OBJECTIVE["maximize"] if tendency.interval_mm is not None
                         else "same_lesion_long_diameter_increase_mm"),
            "violation": ("maximum_of_interval_and_long_diameter_increase_shortfalls_mm"
                          if tendency.interval_mm is not None else "long_diameter_increase_shortfall_mm"),
            "hard_constraints": [*_LOCAL_CONSTRAINTS, "changed_candidate_image"],
        }
    if tendency.interval_mm is None:
        return {
            "maximize": "changed_target_mask_pixels",
            "violation": "unchanged_image_indicator",
            "hard_constraints": [*_LOCAL_CONSTRAINTS, "changed_candidate_image"],
        }
    return _INTERVAL_OBJECTIVE


def _area(mask, spacing):
    return int(np.count_nonzero(mask)) * spacing[0] * spacing[1]


def _boundary(mask):
    padded = np.pad(mask, 1)
    interior = padded[:-2, 1:-1] & padded[2:, 1:-1] & padded[1:-1, :-2] & padded[1:-1, 2:]
    return mask & ~interior


def _overlay(path, image, labels, target_label, window):
    lower, upper = window
    grayscale = np.rint(np.clip((image.astype(float) - lower) / (upper - lower), 0, 1) * 255).astype(np.uint8)
    rgb = np.repeat(grayscale[:, :, np.newaxis], 3, axis=2)
    target = labels == target_label
    rgb[_boundary((labels != 0) & ~target)] = [65, 188, 254]
    rgb[_boundary(target)] = [255, 167, 53]
    with atomic_output(path) as handle:
        Image.fromarray(rgb).save(handle, format="PNG")


def _display_window(material):
    if material.record.get("display_window") is not None:
        return material.record["display_window"]
    lower, upper = [float(value) for value in np.percentile(material.data.image, [1, 99])]
    if lower == upper:
        lower, upper = lower - 0.5, upper + 0.5
    return [lower, upper]


def _write_npz(path, **arrays):
    with atomic_output(path) as handle:
        np.savez_compressed(handle, **arrays)


def _file_record(root, relative):
    return {"path": relative, "sha256": file_digest(root / relative)}


def _source_artifacts(root, materials_path, material, lesion, allowed, protected):
    evidence = {}
    if material.localization:
        source_slice, localization = archive_localized_source(root, materials_path, material)
        evidence["localization"] = localization
        input_digest = localization["prediction_sha256"]
    else:
        archive = f"assets/source-{material.data.sha256}.npz"
        if not (root / archive).exists() or file_digest(root / archive) != material.data.sha256:
            source_file = Path(materials_path).parent / material.record["slice"]
            raw = source_file.read_bytes()
            if sha256(raw).hexdigest() != material.data.sha256:
                raise InputError(f"{material.id}: input slice changed during generation")
            write_bytes(root / archive, raw)
        source_slice = _file_record(root, archive)
        input_digest = material.data.sha256
    display_window = _display_window(material)
    fingerprint = canonical_digest({"image": input_digest, "label": lesion.label, "window": display_window})
    source_overlay = f"assets/source-{fingerprint}.png"
    _overlay(root / source_overlay, material.data.image, material.data.labels, lesion.label, display_window)
    mask_hash = sha256(allowed.tobytes() + protected.tobytes()).hexdigest()
    region_ref = f"assets/region-{fingerprint}-{mask_hash}.npz"
    _write_npz(root / region_ref, allowed_mask=allowed, protected_mask=protected)
    return {"slice": source_slice, "overlay": _file_record(root, source_overlay),
            "region_masks": _file_record(root, region_ref), "display_window": display_window, **evidence}


def _changes(source_image, target, candidate_image, candidate_mask, allowed, protected):
    changed_image = candidate_image != source_image
    changed_mask = candidate_mask != target
    return {
        "changed_image_pixels": int(np.count_nonzero(changed_image)),
        "changed_target_mask_pixels": int(np.count_nonzero(changed_mask)),
        "outside_allowed_image_pixels": int(np.count_nonzero(changed_image & ~allowed)),
        "outside_allowed_mask_pixels": int(np.count_nonzero(changed_mask & ~allowed)),
        "protected_image_pixels": int(np.count_nonzero(changed_image & protected)),
        "target_overlap_protected_pixels": int(np.count_nonzero(candidate_mask & protected)),
    }


def _abnormal(changes):
    return any(changes[key] for key in ("outside_allowed_image_pixels", "outside_allowed_mask_pixels",
                                        "protected_image_pixels", "target_overlap_protected_pixels"))


def _content_digest(image, labels):
    content = sha256()
    for array in (image, labels):
        content.update(array.dtype.str.encode())
        content.update(str(array.shape).encode())
        content.update(np.ascontiguousarray(array).tobytes())
    return content.hexdigest()


def _candidate(root, run, rule_set, material, tendency, lesion, image, labels, mask, diameter, changes, solution,
               artifacts, content):
    positions = np.asarray(solution.positions).tolist()
    candidate_id = canonical_digest({"run": run["run_id"], "positions": positions})
    slice_ref = f"assets/{candidate_id}.npz"
    overlay_ref = f"assets/{candidate_id}.png"
    spacing = material.data.spacing_mm
    spacing_array = {"spacing_mm": np.array(spacing)} if spacing is not None else {}
    _write_npz(root / slice_ref, image=image, lesion_labels=labels, **spacing_array)
    _overlay(root / overlay_ref, image, labels, lesion.label, artifacts["display_window"])
    identity = changes["changed_image_pixels"] == 0
    baseline = run["baseline"]
    if diameter is None:
        lesion_metrics = {"source_area_pixels": baseline["area_pixels"], "candidate_area_pixels": int(mask.sum())}
    else:
        lesion_metrics = {
            "source_diameter_mm": baseline["diameter_mm"], "candidate_diameter_mm": diameter,
            "source_area_mm2": baseline["area_mm2"], "candidate_area_mm2": _area(mask, material.data.spacing_mm),
        }
        changes = {**changes, "long_diameter_delta_mm": diameter - baseline["diameter_mm"]}
    objective_definition = {"objective_definition": run["objective"]} if "objective" in run else {}
    localization = {"localization": artifacts["localization"]} if "localization" in artifacts else {}
    return {
        "candidate_id": candidate_id, "tendency_id": tendency.id, "material_id": material.id,
        "tendency": tendency.handoff(), "binding": rule_set.binding, "engineering_only": rule_set.engineering_only,
        "batch_id": run["batch_id"], "round_id": run["round_id"], "run_id": run["run_id"],
        "original": {"slice": artifacts["slice"], "overlay": artifacts["overlay"], "description": material.record.get("original_description"),
                     "material_kind": material.record["material_kind"], "provenance": material.provenance,
                     "t2_reference": material.record.get("t2_reference"), "sha256": artifacts["slice"]["sha256"],
                     **localization},
        "candidate": {"slice": _file_record(root, slice_ref), "overlay": _file_record(root, overlay_ref),
                      "content_sha256": content},
        "allowed_region": artifacts["region_masks"], "display_window": artifacts["display_window"],
        "lesion": {"id": lesion.id, "source_label": lesion.label, "candidate_label": lesion.label,
                   "localization_source": ("automatic_localization" if localization else
                                           material.record.get("annotation_source", "supplied_slice_annotation")),
                   "source_finding": lesion.findings[tendency.id], "spacing_mm": list(spacing) if spacing is not None else None,
                   **lesion_metrics},
        "method": {"name": run["method"], "parameters": run["parameters"], "seed": run["seed"],
                   "effective_alpha": run["effective_alpha"], "initial_microscale_radius_rc": run["initial_microscale_radius_rc"],
                   "controls_rc": run["controls_rc"], "candidate_controls_rc": positions,
                   "control_min_rc": run["control_min_rc"], "control_max_rc": run["control_max_rc"],
                   "objective": solution.objective, "violation": solution.violation, "evaluations": run["evaluations"],
                   **objective_definition},
        "changes": changes,
        "counts": {"candidates": 1, "changed_candidates": 0 if identity else 1}, "unchanged": identity,
        "qualification": {"quantitative": "pass" if diameter is not None else "not_applicable", "independent_review": "pending",
                          "unverified_qualitative_or_batch_rules": list(tendency.review_rule_ids)},
    }


def run_search(root, materials_path, rule_set, material, tendency, lesion, *, method, seed, settings,
               batch_id=None, round_id=None, prior_candidates=()):
    start = perf_counter()
    parameters = asdict(settings)
    localized_source = {"localization_prediction_sha256": material.localization["prediction_sha256"]} if material.localization else {}
    run_id = canonical_digest({"binding": rule_set.binding, "material": material.id, "source": material.data.sha256,
                              "tendency": tendency.version, "lesion": lesion.id, "method": method, "seed": seed,
                              "settings": parameters, "batch_id": batch_id, "round_id": round_id, **localized_source})
    bounds = tendency.interval_mm
    minimum_increase = max((value for _, value in tendency.diameter_strengthening), default=None)
    uses_diameter = tendency.requires_diameter_measurement
    midpoint = bounds[0] + (bounds[1] - bounds[0]) / 2 if bounds is not None else None
    requires_changed_image = bounds is None or minimum_increase is not None
    run = {
        "run_id": run_id, "batch_id": batch_id, "round_id": round_id, "method": method, "seed": seed,
        "material_id": material.id, "tendency_id": tendency.id, "lesion_id": lesion.id, "parameters": parameters,
        "interval_mm": list(bounds) if bounds is not None else None,
        "evaluations": 0, "candidate_count": 0, "changed_candidate_count": 0,
    }
    if requires_changed_image:
        run["objective"] = _objective(tendency)
    if uses_diameter and material.data.spacing_mm is None:
        run.update({"reason": "source_spacing_missing", "next_action": SPACING_NEXT_ACTION, "elapsed_seconds": perf_counter() - start})
        return run, []
    image = material.data.image
    target = material.data.labels == lesion.label
    protected = (material.data.labels != 0) & ~target
    if material.data.protected is not None:
        protected |= material.data.protected
    try:
        baseline = long_diameter_mm(target, material.data.spacing_mm) if uses_diameter else None
        warp = LocalWarp(image, target, material.data.spacing_mm, allowed_mask=material.data.allowed,
                         protected_mask=protected, n_controls=settings.n_controls,
                         max_displacement_px=settings.max_displacement_px, margin_px=settings.margin_px)
    except ValueError as error:
        run.update({"reason": "invalid_source_geometry", "diagnostic": str(error), "elapsed_seconds": perf_counter() - start})
        return run, []
    baseline_metrics = ({"diameter_mm": baseline, "area_mm2": _area(target, material.data.spacing_mm)}
                        if uses_diameter else {"area_pixels": int(target.sum())})
    run["baseline"] = {
        **baseline_metrics,
        "measurement_satisfies_interval": _distance_to_range(baseline, bounds) == 0.0 if bounds is not None else None,
        "identity_comparison": True, "changed_image_pixels": 0, "changed_target_mask_pixels": 0,
        "source_finding_status": lesion.findings[tendency.id]["status"],
    }
    allowed = np.asarray(warp.allowed_mask, dtype=bool)
    effective_alpha = settings.alpha
    if effective_alpha is None:
        short_side = min(warp.shape)
        effective_alpha = 1 / short_side
        if short_side * effective_alpha < 1:
            effective_alpha = math.nextafter(effective_alpha, math.inf)
    radius = np.floor(effective_alpha * np.array(warp.shape)).astype(int).tolist()
    run["effective_alpha"] = effective_alpha
    run["initial_microscale_radius_rc"] = radius if method != "mhoa" else None
    artifacts = _source_artifacts(root, materials_path, material, lesion, allowed, protected)
    run["baseline"].update(artifacts)
    counts = Counter()
    invalid_geometry = Counter()
    feasible = {}

    def evaluate(positions):
        counts["proposals"] += 1
        try:
            candidate_image, candidate_mask = warp.render(positions)
        except InvalidWarp as error:
            counts["invalid_warp"] += 1
            invalid_geometry[str(error)] += 1
            return float("-inf"), float("inf")
        changes = _changes(image, target, candidate_image, candidate_mask, allowed, protected)
        if _abnormal(changes):
            counts["non_target_abnormal"] += 1
            return float("-inf"), float("inf")
        counts["spatially_valid"] += 1
        if changes["changed_image_pixels"] == 0:
            counts["unchanged_image"] += 1
            if not uses_diameter:
                return 0.0, 1.0
        if not uses_diameter:
            counts["engineering_feasible"] += 1
            feasible[tuple(map(tuple, positions))] = (None, changes)
            return changes["changed_target_mask_pixels"], 0.0

        diameter = long_diameter_mm(candidate_mask, material.data.spacing_mm)
        counts["measured"] += 1
        delta = diameter - baseline
        interval_distance = _distance_to_range(diameter, bounds) if bounds is not None else 0.0
        if interval_distance > 0:
            counts["target_interval_failed"] += 1
        violation = interval_distance
        if minimum_increase is not None:
            shortfall = minimum_increase - delta
            if shortfall > 0:
                counts["strengthening_failed"] += 1
            violation = max(violation, shortfall)
            if violation == 0 and changes["changed_image_pixels"] == 0:
                return float("-inf"), float("inf")
        if violation == 0:
            counts["numeric_feasible"] += 1
            feasible[tuple(map(tuple, positions))] = (diameter, changes)
        return (-abs(diameter - midpoint) if midpoint is not None else delta), violation

    search_started = perf_counter()
    result = search(method, warp.points, warp.shape, warp.lower, warp.upper, evaluate, budget=settings.budget,
                    population_size=settings.population_size, seed=seed, alpha=effective_alpha,
                    top_k=settings.budget if batch_id is not None else settings.top_k)
    run["search_seconds"] = perf_counter() - search_started
    if result.evaluations != counts["proposals"] or result.evaluations != settings.budget:
        raise RuntimeError("the search did not consume the declared shared function evaluation budget")
    proposal_keys = ("proposals", "invalid_warp", "non_target_abnormal", "measured", "unchanged_image",
                     "numeric_feasible", "target_interval_failed")
    if not uses_diameter:
        proposal_keys = ("proposals", "invalid_warp", "non_target_abnormal", "spatially_valid", "unchanged_image",
                         "engineering_feasible")
    elif minimum_increase is not None:
        proposal_keys += ("strengthening_failed",)
    run.update({
        "evaluations": result.evaluations, "controls_rc": np.asarray(warp.points).tolist(),
        "control_min_rc": np.asarray(warp.lower).tolist(), "control_max_rc": np.asarray(warp.upper).tolist(),
        "proposal_counts": {key: counts[key] for key in proposal_keys},
        "invalid_warp_reasons": dict(invalid_geometry),
    })
    candidates = []
    fingerprints = set()
    prior_duplicates = 0
    for solution in result.solutions:
        if len(candidates) == settings.top_k:
            break
        positions = np.asarray(solution.positions)
        diameter, checked_changes = feasible[tuple(map(tuple, positions))]
        candidate_image, candidate_mask = warp.render(positions)
        changes = _changes(image, target, candidate_image, candidate_mask, allowed, protected)
        if changes != checked_changes:
            raise RuntimeError("replaying a feasible solution changed the evaluated result")
        candidate_labels = material.data.labels.copy()
        candidate_labels[target] = 0
        candidate_labels[candidate_mask] = lesion.label
        content = _content_digest(candidate_image, candidate_labels)
        if (material.id, tendency.version, content) in prior_candidates:
            prior_duplicates += 1
            continue
        if content in fingerprints:
            continue
        fingerprints.add(content)
        candidates.append(_candidate(root, run, rule_set, material, tendency, lesion, candidate_image, candidate_labels,
                                     candidate_mask, diameter, changes, solution, artifacts, content))
    if not candidates:
        if prior_duplicates:
            run["reason"] = "only_prior_round_candidates_returned"
        elif counts["numeric_feasible"] or counts["engineering_feasible"]:
            run["reason"] = "no_feasible_solution_returned"
        elif not counts["spatially_valid"]:
            run["reason"] = "all_proposals_invalid"
        elif not uses_diameter:
            run["reason"] = "budget_without_changed_candidate"
        else:
            run["reason"] = "budget_without_feasible_candidate"
    run["candidate_count"] = len(candidates)
    run["changed_candidate_count"] = sum(candidate["counts"]["changed_candidates"] for candidate in candidates)
    if batch_id is not None:
        run["prior_round_duplicates_excluded"] = prior_duplicates
    run["elapsed_seconds"] = perf_counter() - start
    return run, candidates


def handoff(rule_set, materials_digest, *, purpose, runs, candidates, skipped, batch_id=None, round_id=None):
    observed = Counter(candidate["tendency_id"] for candidate in candidates)
    reason_rows = [*skipped, *({"tendency_id": run["tendency_id"], "material_id": run["material_id"],
                                "reasons": [run["reason"]]} for run in runs if run.get("reason"))]
    summaries = []
    for tendency in rule_set.tendencies:
        reasons = sorted({reason for row in reason_rows if row["tendency_id"] == tendency.id for reason in row["reasons"]})
        count = observed[tendency.id]
        summary = {"tendency_id": tendency.id, "candidate_count": count, "reasons": reasons,
                   "zero_result_reasons": (reasons or ["not_requested_or_no_candidate_quota"]) if not count else []}
        if not count and reasons:
            summary["tendency"] = tendency.handoff()
        summaries.append(summary)
    objective = _INTERVAL_OBJECTIVE
    if any(tendency.interval_mm is None or tendency.diameter_strengthening for tendency in rule_set.tendencies):
        objective = {"by_tendency": {tendency.id: _objective(tendency) for tendency in rule_set.tendencies}}
    return {
        "schema_version": HANDOFF_SCHEMA, "purpose": purpose, "rule_purpose": rule_set.purpose,
        "engineering_only": rule_set.engineering_only, "task_id": rule_set.task_id, "binding": rule_set.binding,
        "batch_id": batch_id, "round_id": round_id, "materials_digest": materials_digest, "tendencies": summaries,
        "target_count": rule_set.target_count, "cumulative_batch_candidate_limit": rule_set.candidate_limit,
        "candidate_count": len(candidates), "changed_candidate_count": sum(row["counts"]["changed_candidates"] for row in candidates),
        "objective": objective,
        "runs": runs, "skipped": skipped, "candidates": candidates,
    }


def comparison_summary(runs, candidates):
    summaries = {}
    for method in METHODS:
        trials = [run for run in runs if run["method"] == method]
        rows = [candidate for candidate in candidates if candidate["method"]["name"] == method]
        denominator = sum(run["evaluations"] for run in trials)
        numeric_denominator = sum(run["evaluations"] for run in trials
                                  if run["interval_mm"] is not None or "strengthening_failed" in run.get("proposal_counts", {}))
        numeric = sum(run.get("proposal_counts", {}).get("numeric_feasible", 0) for run in trials)
        abnormal = sum(run.get("proposal_counts", {}).get("non_target_abnormal", 0) for run in trials)
        summaries[method] = {
            "candidate_producing_runs": {"numerator": sum(bool(run["candidate_count"]) for run in trials), "denominator": len(trials)},
            "numeric_feasibility_in_proposals": ({"numerator": numeric, "denominator": numeric_denominator}
                                                 if numeric_denominator or not denominator else None),
            "non_target_abnormal_proposals": {"numerator": abnormal, "denominator": denominator},
            "unchanged_candidate_images": {"numerator": sum(row["unchanged"] for row in rows), "denominator": len(rows)},
            "complete_tendency_review": "pending_independent_review",
            "evaluations": denominator, "search_seconds": sum(run.get("search_seconds", 0) for run in trials),
        }
    return summaries
