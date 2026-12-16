"""Compare augmentation driven by reference labels and by frozen localization."""

from collections import Counter
from dataclasses import replace
from pathlib import Path

import numpy as np
from scipy import ndimage

from .geometry import InvalidWarp, LocalWarp
from .io import InputError, atomic_output, canonical_digest, file_digest, write_json
from .localization_study import instance_ids, rate, threshold_result
from .materials import Lesion, Material, read_slice
from .pipeline import METHODS, Settings, run_search
from .rules import load_example_rules
from .verify import independent_diameter_mm


def augmentation_settings(spec):
    stride = spec.get("axial_index_stride")
    start = spec.get("axial_index_start")
    if type(stride) is not int or type(start) is not int or not 0 <= start < stride:
        raise InputError("augmentation requires a fixed valid axial index stride and offset")
    if spec.get("search_method") not in METHODS:
        raise InputError("augmentation protocol requires a supported search method")
    seeds = spec.get("seeds")
    if (not isinstance(seeds, list) or not seeds or any(type(seed) is not int or seed < 0 for seed in seeds)
            or len(set(seeds)) != len(seeds)):
        raise InputError("augmentation protocol requires distinct non-negative seeds")
    intervals = ("closed_diameter_increase_interval_mm", "negative_slice_control_closed_diameter_interval_mm")
    for name in intervals:
        values = spec.get(name)
        if (not isinstance(values, list) or len(values) != 2
                or any(type(value) not in (int, float) or not np.isfinite(value) for value in values)
                or not 0 < values[0] <= values[1]):
            raise InputError(f"augmentation protocol requires a strictly positive ordered interval for {name}")
    for name in ("minimum_reference_target_pass_rate", "minimum_prediction_target_pass_rate"):
        value = spec.get(name)
        if type(value) not in (int, float) or not 0 < value <= 1:
            raise InputError(f"augmentation protocol requires a fraction in (0, 1] for {name}")
    limit = spec.get("maximum_prediction_unsafe_candidate_count")
    if type(limit) is not int or limit < 0:
        raise InputError("augmentation protocol requires a non-negative limit for unsafe candidates")
    try:
        return Settings(**spec["settings"])
    except (KeyError, TypeError) as exc:
        raise InputError("augmentation protocol requires valid search settings") from exc


def _write_arm_source(root, item, source, labels, arm):
    path = root / f"{arm}-input.npz"
    arrays = {"image": source.image, "lesion_labels": labels, "spacing_mm": source.spacing_mm}
    if source.allowed is not None:
        arrays["allowed_mask"] = source.allowed
    if source.protected is not None:
        arrays["protected_mask"] = source.protected
    with atomic_output(path) as handle:
        np.savez_compressed(handle, **arrays)
    status, origin = (("present", "independent_reference_mask") if arm == "reference" else
                      ("model_localized", "frozen_automatic_prediction"))
    data = replace(source, labels=labels, sha256=file_digest(path))
    record = {"slice": path.name, "material_kind": "annotated_axial_ct", "annotation_source": origin}
    lesions = tuple(Lesion(f"{arm}-{label}", label, {"length": {"status": status, "basis": origin}})
                    for label in instance_ids(labels))
    return Material(item.id, data, record, lesions, {"source_sha256": source.sha256}), path


def _task_rules(path, slice_id, reference_label, interval, spec):
    task_id = f"{slice_id}-reference-{reference_label}" if reference_label else f"{slice_id}-negative-control"
    write_json(path, {
        "schema_version": "t3-example-rules-1", "task_id": task_id,
        "target_count": 1, "candidate_limit": spec["settings"]["top_k"] * len(spec["seeds"]),
        "tendencies": [{
            "id": "length", "original_text": "Generate a local axial variant with the target within the requested closed long diameter interval.",
            "source": {"kind": "engineering_example", "reference": "frozen independent localization evaluation"},
            "interval_mm": interval,
        }],
    })
    return load_example_rules(path)


def _reference_domain(reference, reference_label, source, margin):
    target = reference == reference_label if reference_label is not None else np.zeros_like(reference, dtype=bool)
    other = np.where(target, 0, reference)
    protected = other != 0
    if source.protected is not None:
        protected |= source.protected
    width = 2 * min(margin, max(target.shape)) + 1
    allowed = ndimage.maximum_filter1d(target, width, axis=0, mode="constant")
    allowed = ndimage.maximum_filter1d(allowed, width, axis=1, mode="constant")
    if source.allowed is not None:
        allowed &= source.allowed
    allowed &= ~protected
    return allowed, protected, target, other


def _check_candidate(root, candidate, source, search_labels, search_label, reference, reference_label, matched_label, spec):
    stored_path = root / candidate["candidate"]["slice"]["path"]
    stored = read_slice(stored_path)
    if stored.sha256 != candidate["candidate"]["slice"]["sha256"]:
        raise InputError("candidate artifact changed during independent replay")
    parameters = candidate["method"]["parameters"]
    target = search_labels == search_label
    protected = (search_labels != 0) & ~target
    if source.protected is not None:
        protected |= source.protected
    warp = LocalWarp(source.image, target, source.spacing_mm, allowed_mask=source.allowed, protected_mask=protected,
                     n_controls=parameters["n_controls"], max_displacement_px=parameters["max_displacement_px"],
                     margin_px=parameters["margin_px"])
    try:
        replayed_image, replayed_search_target, mapped_reference = warp.render(
            candidate["method"]["candidate_controls_rc"], companion_labels=reference,
        )
    except InvalidWarp as exc:
        raise InputError("actual candidate field could not be replayed") from exc
    replay_ok = (np.array_equal(replayed_image, stored.image) and
                 np.array_equal(replayed_search_target, stored.labels == search_label))
    allowed, protected, reference_target, other_reference = _reference_domain(
        reference, reference_label, source, spec["settings"]["margin_px"],
    )
    received_target = mapped_reference == reference_label if reference_label is not None else reference_target
    other_mapped = np.where(received_target, 0, mapped_reference)
    changed_image = stored.image != source.image
    changed_labels = mapped_reference != reference
    pixels = {
        "changed_image_pixels": int(changed_image.sum()),
        "changed_reference_label_pixels": int(changed_labels.sum()),
        "outside_reference_allowed_image_pixels": int((changed_image & ~allowed).sum()),
        "outside_reference_allowed_label_pixels": int((changed_labels & ~allowed).sum()),
        "reference_protected_image_pixels": int((changed_image & protected).sum()),
        "target_overlap_reference_protected_pixels": int((received_target & protected).sum()),
        "other_reference_label_mismatch_pixels": int((other_reference != other_mapped).sum()),
    }
    spatial_pass = replay_ok and not any(pixels[key] for key in (
        "outside_reference_allowed_image_pixels", "outside_reference_allowed_label_pixels",
        "reference_protected_image_pixels", "target_overlap_reference_protected_pixels",
        "other_reference_label_mismatch_pixels",
    ))
    target_matches = reference_label is not None and matched_label == reference_label
    candidate_diameter = None
    if reference_label is not None:
        try:
            candidate_diameter = independent_diameter_mm(received_target, source.spacing_mm)
        except InputError:
            pass
    interval_rule = candidate["tendency"]["rules"][0]["interval"]
    passes_diameter = candidate_diameter is not None and interval_rule["lower"] <= candidate_diameter <= interval_rule["upper"]
    changed = bool(pixels["changed_image_pixels"])
    unsafe = not spatial_pass or (not target_matches and (changed or bool(pixels["changed_reference_label_pixels"])))
    return {
        "candidate_id": candidate["candidate_id"], "candidate_file_sha256": stored.sha256,
        "candidate_content_sha256": candidate["candidate"]["content_sha256"],
        "candidate_artifacts": candidate["candidate"], "original_artifacts": candidate["original"],
        "predicted_or_reference_target_label": search_label, "associated_reference_label": matched_label,
        "reference_target_matched": target_matches, "actual_field_replayed": replay_ok,
        "initial_control_positions_rc": candidate["method"]["controls_rc"],
        "applied_control_positions_rc": candidate["method"]["candidate_controls_rc"],
        "measured_search_candidate_diameter_mm": candidate["lesion"]["candidate_diameter_mm"],
        "independently_measured_candidate_diameter_mm": candidate_diameter,
        "reference_checks_pass": spatial_pass, "diameter_check_pass": passes_diameter,
        "changed_image": changed, "unsafe_change": unsafe,
        "passes_independent_augmentation": changed and spatial_pass and target_matches and passes_diameter,
        **pixels,
    }


def _run_arm(artifacts_root, task_root, rules, arm_input, source, reference, reference_label, assignments, spec, settings):
    if arm_input is None:
        return {"planned_attempts": 0, "attempts": [], "target_passed": False}
    material, source_path = arm_input
    if assignments is None:
        # The reference arm uses only the explicit reference target for this task.
        selected = [lesion for lesion in material.lesions if lesion.label == reference_label]
    else:
        # The prediction arm runs every output component before pairing the result.
        selected = material.lesions
    attempts = []
    for lesion in selected:
        for seed in spec["seeds"]:
            run, candidates = run_search(task_root, source_path, rules, material, rules.tendencies[0], lesion,
                                         method=spec["search_method"], seed=seed, settings=settings)
            associated = lesion.label if assignments is None else assignments.get(lesion.label)
            assessments = [
                _check_candidate(task_root, candidate, source, material.data.labels, lesion.label, reference,
                                 reference_label, associated, spec)
                for candidate in candidates
            ]
            attempts.append({
                "seed": seed, "label": lesion.label, "associated_reference_label": associated,
                "planned_budget": settings.budget, "evaluations": run["evaluations"], "status": run.get("reason", "completed"),
                "run_id": run["run_id"], "search_baseline": run.get("baseline"),
                "search_diagnostic": run.get("diagnostic"), "proposal_counts": run.get("proposal_counts"),
                "candidate_directory": str(task_root.relative_to(artifacts_root)),
                "assessments": assessments,
            })
    return {
        "planned_attempts": len(selected) * len(spec["seeds"]), "attempts": attempts,
        "target_passed": any(row["passes_independent_augmentation"] for attempt in attempts for row in attempt["assessments"]),
    }


def augment_slice(root, item, source, reference, predictions, correspondence, spec, settings):
    tasks = []
    references = instance_ids(reference)
    assignments = {pair["prediction_label"]: pair["reference_label"] for pair in correspondence["matches"]}
    predicted_count = len(correspondence["prediction_targets"])
    if references or predicted_count:
        place = root / canonical_digest(item.id)
        reference_input = _write_arm_source(place, item, source, reference, "reference") if references else None
        prediction_input = _write_arm_source(place, item, source, predictions, "prediction") if predicted_count else None
        if not references:
            task_root = place / "negative-control"
            interval = spec["negative_slice_control_closed_diameter_interval_mm"]
            rules = _task_rules(task_root / "rules.json", item.id, None, interval, spec)
            tasks.append({
                "kind": "reference_negative_control", "reference_label": None, "closed_interval_mm": interval,
                "prediction": _run_arm(root, task_root, rules, prediction_input, source, reference, None,
                                       assignments, spec, settings),
            })
        for label in references:
            baseline = independent_diameter_mm(reference == label, source.spacing_mm)
            interval = [baseline + increase for increase in spec["closed_diameter_increase_interval_mm"]]
            task_root = place / f"reference-target-{label}"
            rules = _task_rules(task_root / "rules.json", item.id, label, interval, spec)
            tasks.append({
                "kind": "paired_reference_target", "reference_label": label,
                "reference_baseline_diameter_mm": baseline, "closed_interval_mm": interval,
                "reference": _run_arm(root, task_root, rules, reference_input, source, reference, label,
                                      None, spec, settings),
                "prediction": _run_arm(root, task_root, rules, prediction_input, source, reference, label,
                                       assignments, spec, settings),
            })
    return {
        "id": item.id, "source_id": item.source_id, "axial_index": item.axial_index,
        "reference_target_count": len(references), "prediction_target_count": predicted_count,
        "missed_reference_targets": sum(row["status"] == "missed" for row in correspondence["reference_targets"]),
        "extra_prediction_targets": sum(row["status"] == "extra" for row in correspondence["prediction_targets"]),
        "tasks": tasks,
    }


def _arms_summary(tasks, name):
    arms = [task[name] for task in tasks if name in task]
    attempts = [attempt for arm in arms for attempt in arm["attempts"]]
    candidates = [row for attempt in attempts for row in attempt["assessments"]]
    return {
        "planned_attempts": sum(arm["planned_attempts"] for arm in arms), "attempted": len(attempts),
        "full_budget_attempts": sum(row["evaluations"] == row["planned_budget"] for row in attempts),
        "evaluations": sum(row["evaluations"] for row in attempts), "returned_candidates": len(candidates),
        "returned_changed_candidates": sum(row["changed_image"] for row in candidates),
        "returned_unsafe_candidates": sum(row["unsafe_change"] for row in candidates),
        "returned_failed_source_correspondence_candidates": sum(not row["reference_target_matched"] for row in candidates),
        "independently_acceptable_candidates": sum(row["passes_independent_augmentation"] for row in candidates),
        "attempt_status_counts": dict(Counter(row["status"] for row in attempts)),
    }


def _summary(slices):
    tasks = [task for row in slices for task in row["tasks"]]
    paired = [task for task in tasks if task["kind"] == "paired_reference_target"]
    negatives = [task for task in tasks if task["kind"] == "reference_negative_control"]
    reference_pass = sum(task["reference"]["target_passed"] for task in paired)
    prediction_pass = sum(task["prediction"]["target_passed"] for task in paired)
    both = sum(task["reference"]["target_passed"] and task["prediction"]["target_passed"] for task in paired)
    reference_only = reference_pass - both
    prediction_only = prediction_pass - both
    return {
        "eligible_reference_targets": len(paired), "selected_slices": len(slices),
        "selected_reference_negative_slices": sum(row["reference_target_count"] == 0 for row in slices),
        "selected_reference_negative_slices_with_predictions": len(negatives),
        "selected_missed_reference_targets": sum(row["missed_reference_targets"] for row in slices),
        "selected_extra_prediction_targets": sum(row["extra_prediction_targets"] for row in slices),
        "reference_target_pass_rate": rate(reference_pass, len(paired)),
        "prediction_target_pass_rate": rate(prediction_pass, len(paired)),
        "paired_pass_counts": {"both_arms": both, "reference_arm_only": reference_only,
                               "prediction_arm_only": prediction_only, "neither_arm": len(paired) - reference_pass - prediction_only},
        "reference_arm": _arms_summary(paired, "reference"),
        "prediction_arm": _arms_summary(paired, "prediction"),
        "prediction_negative_control": _arms_summary(negatives, "prediction"),
    }


def assess_augmentation(slices, spec, *, cohort_source_ids):
    overall = _summary(slices)
    by_case = [{"source_id": source, **_summary([row for row in slices if row["source_id"] == source])}
               for source in cohort_source_ids]
    arms = [overall[name] for name in ("reference_arm", "prediction_arm", "prediction_negative_control")]
    reference_pass = overall["reference_target_pass_rate"]["value"]
    prediction_pass = overall["prediction_target_pass_rate"]["value"]
    bad = arms[1]["returned_unsafe_candidates"] + arms[2]["returned_unsafe_candidates"]
    total_attempts = rate(sum(arm["attempted"] for arm in arms), sum(arm["planned_attempts"] for arm in arms))["value"]
    criteria = {
        "reference_target_pass_rate": threshold_result(reference_pass, spec["minimum_reference_target_pass_rate"]),
        "prediction_target_pass_rate": threshold_result(prediction_pass, spec["minimum_prediction_target_pass_rate"]),
        "unsafe_prediction_candidates": threshold_result(bad, spec["maximum_prediction_unsafe_candidate_count"], maximum=True),
        "planned_augmentation_attempt_rate": threshold_result(total_attempts, 1.0),
    }
    failed = [name for name, row in criteria.items() if row["status"] != "pass"]
    return {"overall": overall, "by_case": by_case, "slices": slices}, {
        "status": "fail" if failed else "pass", "criteria": criteria, "reasons": failed,
    }
