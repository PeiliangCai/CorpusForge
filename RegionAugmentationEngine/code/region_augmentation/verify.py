"""Simulate T4 numerical readback with independent measurement and pixel checks."""

from hashlib import sha256
from math import isclose
from pathlib import Path

import numpy as np
from scipy import ndimage

from .io import InputError, canonical_digest, file_digest, load_json
from .localization import verify_localized_source
from .materials import (
    CT_AXIAL_SCOPE, UNANNOTATED_KIND, auto_localization_authorization_purpose, automatic_localization_applies, read_slice,
)
from .rules import diameter_strengthening_minimum_mm, load_example_rules, read_t2


def _require_single_lesion(mask):
    if ndimage.label(mask, structure=np.ones((3, 3), dtype=bool))[1] != 1:
        raise InputError("target annotation does not contain exactly one 8-connected lesion")


def independent_diameter_mm(mask, spacing):
    if spacing is None:
        raise InputError("independent millimetre measurement requires physical pixel spacing")
    _require_single_lesion(mask)
    edge = mask & ~ndimage.binary_erosion(mask)
    points = np.argwhere(edge)
    longest = 0.0
    for start in range(0, points.shape[0], 256):
        offsets = points[start:start + 256, None, :] - points[None, :, :]
        distances = np.hypot(offsets[:, :, 0] * spacing[0], offsets[:, :, 1] * spacing[1])
        longest = max(longest, float(distances.max()))
    return longest


def _artifact(root, record):
    path = (root / record["path"]).resolve()
    if not path.is_relative_to(root) or not path.is_file() or file_digest(path) != record["sha256"]:
        raise InputError(f"missing or changed handoff artifact {record['path']}")
    return path


def _authorities(root, handoff):
    if handoff["rule_purpose"] == "review" and handoff["purpose"] != "t2_capability_probe":
        raise InputError("T2 review handoffs are limited to T3 capability probes")
    source_path = _artifact(root, handoff["rule_source"])
    if handoff["rule_purpose"] == "engineering_example":
        source = load_example_rules(source_path)
        if source.binding != handoff["binding"] or handoff["engineering_only"] is not True:
            raise InputError("archived engineering rules differ from the handoff binding")
        return {tendency.id: tendency.handoff() for tendency in source.tendencies}, {}
    view = read_t2(source_path, consumer="T4", purpose=handoff["rule_purpose"], expected_binding=handoff["binding"])
    if view["binding"] != handoff["binding"] or view["engineeringOnly"] is not handoff["engineering_only"]:
        raise InputError("T4 read a different T2 rule binding or purpose")
    sources = {source["id"]: source for source in view["snapshot"]["tendencies"]}
    authorities = {row["tendencyId"]: {
        "id": row["tendencyId"], "version": row["tendencyVersion"],
        "source": sources[row["tendencyId"]], "original_text": row["originalText"],
        "adopted_text": row["adoptedText"],
        "rules": [rule for rule in view["rules"] if rule.get("tendencyId") == row["tendencyId"]],
    } for row in view["model"]["tendencies"]}
    references = view["snapshot"]["confirmed_values"]["references"] if view["purpose"] == handoff["rule_purpose"] else []
    return authorities, {reference["id"]: reference for reference in references}


def _same_content_hash(image, labels):
    state = sha256()
    for array in (image, labels):
        state.update(array.dtype.str.encode())
        state.update(str(array.shape).encode())
        state.update(np.ascontiguousarray(array).tobytes())
    return state.hexdigest()


def _assess(root, handoff, candidate, authority, reference):
    if (candidate["binding"] != handoff["binding"] or candidate["batch_id"] != handoff["batch_id"]
            or candidate["round_id"] != handoff["round_id"]
            or candidate["engineering_only"] is not handoff["engineering_only"]
            or any(candidate["tendency"].get(key) != value for key, value in authority.items())):
        raise InputError(f"candidate {candidate['candidate_id']} differs from the bound task or full tendency")
    source = read_slice(_artifact(root, candidate["original"]["slice"]), allow_missing_spacing=True)
    localization_report = {}
    if candidate["original"]["material_kind"] == UNANNOTATED_KIND:
        localization = verify_localized_source(root, candidate["original"], source, candidate["material_id"])
        authorized_use = auto_localization_authorization_purpose(handoff["rule_purpose"], handoff["engineering_only"])
        localized_sources = [row for row in handoff.get("automatic_localization", [])
                             if row.get("material_id") == candidate["material_id"]]
        if (len(localized_sources) != 1 or
                any(localization.get(key) != value for key, value in localized_sources[0].items()) or
                localization.get("purpose") != authorized_use or
                candidate["lesion"]["localization_source"] != "automatic_localization" or
                candidate["lesion"]["source_finding"] != {
                    "status": "model_localized", "basis": localization["annotation_ref"],
                    "evidence_kind": "automatic_localization",
                } or not automatic_localization_applies(
                    authorized_use, authority["source"], authority["rules"], localization["model"]["scope"],
                )):
            raise InputError("candidate differs from its automatic localization evidence or numerical scope")
        if authorized_use == "dispatch":
            identity = candidate["original"].get("t2_reference")
            if (reference is None or not isinstance(identity, dict)
                    or identity.get("image_ref") != reference.get("imageRef")
                    or identity.get("annotation_ref") != reference.get("annotationRef")
                    or reference.get("annotationRef") != localization["annotation_ref"]
                    or identity.get("cancer_type") != reference.get("cancerType")
                    or reference.get("cancerType") != localization["model"]["scope"]["cancer_type"]
                    or reference.get("lesionRef") != candidate["lesion"]["id"]
                    or reference.get("modality", "").strip().upper() != "CT"
                    or not CT_AXIAL_SCOPE.fullmatch(reference.get("scope", "").strip())
                    or tuple(reference.get("pixelSpacingMm") or ()) != source.spacing_mm
                    or (reference.get("npzSha256") is not None and reference["npzSha256"] != localization["source_sha256"])
                    or (reference.get("imageRef") != localization["image_ref"]
                        and reference.get("npzSha256") != localization["source_sha256"])):
                raise InputError("automatic localization differs from the bound T2 source or lesion")
        localization_report = {"automatic_localization": localization}
    result = read_slice(_artifact(root, candidate["candidate"]["slice"]), allow_missing_spacing=True)
    _artifact(root, candidate["original"]["overlay"])
    _artifact(root, candidate["candidate"]["overlay"])
    with np.load(_artifact(root, candidate["allowed_region"]), allow_pickle=False) as masks:
        allowed = masks["allowed_mask"]
        protected = masks["protected_mask"]
    lesion = candidate["lesion"]
    spacing_record = lesion["spacing_mm"]
    if (source.spacing_mm != result.spacing_mm or source.spacing_mm != (tuple(spacing_record) if spacing_record is not None else None)
            or source.image.shape != result.image.shape or allowed.shape != source.image.shape
            or protected.shape != source.image.shape or allowed.dtype.kind != "b" or protected.dtype.kind != "b"
            or source.image.dtype != result.image.dtype or source.labels.dtype != result.labels.dtype):
        raise InputError("source and candidate do not share the recorded grid, units, masks and pixel type")
    if _same_content_hash(result.image, result.labels) != candidate["candidate"]["content_sha256"]:
        raise InputError("candidate array contents differ from the handoff digest")
    raw_mask = source.labels == lesion["source_label"]
    new_mask = result.labels == lesion["candidate_label"]
    other_source = np.where(raw_mask, 0, source.labels)
    other_candidate = np.where(new_mask, 0, result.labels)
    expected_protected = other_source != 0
    if source.protected is not None:
        expected_protected |= source.protected
    margin = min(candidate["method"]["parameters"]["margin_px"], max(raw_mask.shape))
    width = 2 * margin + 1
    row_dilation = ndimage.maximum_filter1d(raw_mask, size=width, axis=0, mode="constant")
    expected_allowed = ndimage.maximum_filter1d(row_dilation, size=width, axis=1, mode="constant")
    if source.allowed is not None:
        expected_allowed &= source.allowed
    expected_allowed &= ~expected_protected
    region_matches = bool(np.array_equal(allowed, expected_allowed) and np.array_equal(protected, expected_protected))
    changed_image = source.image != result.image
    changed_mask = raw_mask != new_mask
    changes = {
        "changed_image_pixels": int(changed_image.sum()), "changed_target_mask_pixels": int(changed_mask.sum()),
        "outside_allowed_image_pixels": int(changed_image[~allowed].sum()),
        "outside_allowed_mask_pixels": int(changed_mask[~allowed].sum()),
        "protected_image_pixels": int(changed_image[protected].sum()),
        "target_overlap_protected_pixels": int(new_mask[protected].sum()),
    }
    other_mismatches = int(np.count_nonzero(other_source != other_candidate))
    protected_other = bool(np.all(protected[other_source != 0]))
    image_unchanged = changes["changed_image_pixels"] == 0
    measurements = [rule for rule in authority["rules"] if rule["kind"] == "measurement_range"]
    unresolved_visual = [rule["id"] for rule in authority["rules"] if rule["kind"] not in ("measurement_range", "batch_share")]
    unresolved_batch = [rule["id"] for rule in authority["rules"] if rule["kind"] == "batch_share"]
    strength_rules = [rule for rule in authority["rules"] if rule["kind"] == "strengthen_finding"]
    minima = {rule["id"]: diameter_strengthening_minimum_mm(rule) for rule in strength_rules}
    strengthening = []
    if measurements or any(value is not None for value in minima.values()):
        old_diameter = independent_diameter_mm(raw_mask, source.spacing_mm)
        new_diameter = independent_diameter_mm(new_mask, result.spacing_mm)
        delta = new_diameter - old_diameter
        measurement_fields = {"source_diameter_mm": old_diameter, "candidate_diameter_mm": new_diameter, "delta_mm": delta}
        strengthening = [{"rule_id": rule_id, "required_minimum_delta_mm": minimum, "passes": delta >= minimum}
                         for rule_id, minimum in minima.items() if minimum is not None]
        passed = (all(rule["interval"]["lower"] <= new_diameter <= rule["interval"]["upper"] for rule in measurements)
                  and all(row["passes"] for row in strengthening))
        spacing_area = source.spacing_mm[0] * source.spacing_mm[1]
        metrics_match = (
            isclose(old_diameter, lesion["source_diameter_mm"], abs_tol=1e-10) and
            isclose(new_diameter, lesion["candidate_diameter_mm"], abs_tol=1e-10) and
            isclose(delta, candidate["changes"]["long_diameter_delta_mm"], abs_tol=1e-10) and
            isclose(int(raw_mask.sum()) * spacing_area, lesion["source_area_mm2"], abs_tol=1e-10) and
            isclose(int(new_mask.sum()) * spacing_area, lesion["candidate_area_mm2"], abs_tol=1e-10)
        )
    else:
        _require_single_lesion(raw_mask)
        _require_single_lesion(new_mask)
        passed = None
        measurement_fields = {"quantitative_status": "not_applicable"}
        if source.spacing_mm is None:
            measurement_fields["physical_pixel_spacing_status"] = "missing"
        metrics_match = (
            lesion.get("source_area_pixels") == int(raw_mask.sum()) and lesion.get("candidate_area_pixels") == int(new_mask.sum())
            and "source_diameter_mm" not in lesion and "candidate_diameter_mm" not in lesion
            and "source_area_mm2" not in lesion and "candidate_area_mm2" not in lesion
            and "long_diameter_delta_mm" not in candidate["changes"]
        )
    matches_record = metrics_match and (
        all(candidate["changes"].get(key) == value for key, value in changes.items()) and
        source.sha256 == candidate["original"]["sha256"] and candidate["unchanged"] is image_unchanged and
        candidate["counts"] == {"candidates": 1, "changed_candidates": 0 if image_unchanged else 1}
    )
    if passed is None or strength_rules:
        source_observation = lesion.get("source_finding", {})
        basis = source_observation.get("basis")
        observation_recorded = source_observation.get("status") == "present" and isinstance(basis, str) and bool(basis.strip())
        measurement_fields["source_finding_observation_recorded"] = observation_recorded
        qualification = candidate["qualification"]
        review_ids = [rule["id"] for rule in authority["rules"] if rule["kind"] != "measurement_range"]
        expected_objective = changes["changed_target_mask_pixels"]
        if strength_rules:
            measurement_fields["strengthening_measurements"] = strengthening
            expected_objective = measurement_fields.get("delta_mm", 0)
            if measurements:
                lower = max(rule["interval"]["lower"] for rule in measurements)
                upper = min(rule["interval"]["upper"] for rule in measurements)
                expected_objective = -abs(measurement_fields["candidate_diameter_mm"] - (lower + (upper - lower) / 2))
        matches_record = (
            matches_record and observation_recorded and not image_unchanged and len(strengthening) == len(strength_rules)
            and bool(unresolved_visual) and candidate["tendency"].get("t4_review_rule_ids") == review_ids
            and qualification == {"quantitative": "not_applicable" if passed is None else "pass", "independent_review": "pending",
                                  "unverified_qualitative_or_batch_rules": review_ids}
            and candidate["method"]["violation"] == 0
            and isclose(candidate["method"]["objective"], expected_objective, abs_tol=1e-10)
        )
    spatial_checks_pass = (region_matches and protected_other and not other_mismatches and
                           not any(changes[key] for key in ("outside_allowed_image_pixels", "outside_allowed_mask_pixels",
                                                            "protected_image_pixels", "target_overlap_protected_pixels")))
    return {
        "candidate_id": candidate["candidate_id"], "tendency_id": candidate["tendency_id"],
        **localization_report,
        **measurement_fields,
        "matches_generation_record": matches_record, "passes_numeric_rules": passed, "spatial_checks_pass": spatial_checks_pass,
        "region_masks_match_independent_reconstruction": region_matches,
        "other_lesion_label_mismatch_pixels": other_mismatches, "other_lesions_are_protected": protected_other,
        **changes, "unresolved_visual_rule_ids": unresolved_visual, "batch_rule_ids_for_t4": unresolved_batch,
        "unchanged_image": image_unchanged,
        "eligible_for_simulated_selection": matches_record and passed is True and spatial_checks_pass and not unresolved_visual
                                          and not image_unchanged and handoff["purpose"] != "t2_capability_probe",
    }


def verify_handoff(manifest_path, *, include_feedback=False):
    manifest_path = Path(manifest_path).resolve()
    root = manifest_path.parent
    handoff = load_json(manifest_path)
    if not isinstance(handoff, dict) or handoff.get("schema_version") != "t3-candidate-handoff-1":
        raise InputError("expected a t3-candidate-handoff-1 manifest")
    if include_feedback and (not handoff["engineering_only"] or handoff["purpose"] != "batch_round"):
        raise InputError("simulated T4 feedback is limited to engineering batch rounds")
    authorities, references = _authorities(root, handoff)
    candidates = handoff["candidates"]
    if handoff["candidate_count"] != len(candidates) or len({row["candidate_id"] for row in candidates}) != len(candidates):
        raise InputError("candidate manifest count and identifiers disagree")
    if not all(candidate["tendency_id"] in authorities for candidate in candidates):
        raise InputError("candidate references a tendency outside the archived rules")
    assessments = [_assess(root, handoff, row, authorities[row["tendency_id"]], references.get(row["material_id"]))
                   for row in candidates]
    report = {
        "schema_version": "t3-simulated-t4-readback-1", "purpose": "independent_numeric_and_spatial_readback",
        "simulated_t4": True, "source_purpose": handoff["purpose"], "binding": handoff["binding"],
        "fully_reviewed_for_clinical_use": False, "reviewed_candidate_count": len(assessments), "assessments": assessments,
    }
    generated_tendency_ids = {candidate["tendency_id"] for candidate in candidates}
    zero_candidate_tendencies = []
    for row in handoff.get("tendencies", []):
        if "tendency" not in row:
            continue
        tendency_id = row["tendency_id"]
        authority = authorities.get(tendency_id)
        if (authority is None or row["candidate_count"] != 0 or tendency_id in generated_tendency_ids
                or any(row["tendency"].get(key) != value for key, value in authority.items())):
            raise InputError(f"zero-candidate tendency {tendency_id} differs from the bound rules or candidate count")
        zero_candidate_tendencies.append(row)
    if zero_candidate_tendencies:
        report["zero_candidate_tendencies"] = zero_candidate_tendencies
    generation_skipped = [row for row in handoff.get("skipped", []) if "source_material" in row]
    if generation_skipped:
        report["generation_skipped"] = generation_skipped
    if include_feedback:
        batch_rules = [rule["id"] for authority in authorities.values() for rule in authority["rules"] if rule["kind"] == "batch_share"]
        if batch_rules:
            report["batch_rule_ids_for_t4"] = batch_rules
        selected = []
        seen = set()
        for candidate, assessment in zip(candidates, assessments):
            if not batch_rules and assessment["eligible_for_simulated_selection"]:
                pair_id = canonical_digest({"content": candidate["candidate"]["content_sha256"],
                                            "tendency_version": candidate["tendency"]["version"]})
                if pair_id not in seen:
                    selected.append({"candidate_id": candidate["candidate_id"], "pair_id": pair_id})
                    seen.add(pair_id)
        report["feedback"] = {"schema_version": "t3-t4-feedback-1", "batch_id": handoff["batch_id"], "round_id": handoff["round_id"],
                              "binding": handoff["binding"], "simulated_t4": True, "selected": selected}
    return report
