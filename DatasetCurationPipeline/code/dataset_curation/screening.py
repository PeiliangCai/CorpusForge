"""Review T3 candidates using independent image evidence and the official T2 rules."""

from collections import Counter
from hashlib import sha256
import math
from pathlib import Path

from ._screening_findings import OBSERVATION_SCHEMA, evaluate_tendency, read_observations, verify_observation
from ._screening_input import (
    AXIAL_CT, MANIFEST_SCHEMA, ScreeningError, archived_review_authority, canonical_digest, generation_authority, index_rows,
    is_count, is_digest, is_number, is_text, read_bytes, read_document, read_json, read_preflight, read_t2_handoff,
    require, revised_authority,
)
from ._screening_pixels import inspect_pixels
from .captions import caption_measurement_issue


REPORT_SCHEMA = "t4-screening-report-1"
_MATERIAL_KINDS = ("synthetic", "annotated_axial_ct", "unannotated_axial_ct")
_CANDIDATE_STATUSES = ("passed", "excluded", "pending_review", "rule_gap")
_MANIFEST_PURPOSES = ("batch_round", "independent_method_comparison", "standalone_trial", "t2_capability_probe")

__all__ = ["ScreeningError", "read_preflight", "read_t2_handoff", "screen_round"]


def _verify_run(row, runs, manifest):
    key = row["candidate_id"]
    for field in ("tendency", "original", "candidate", "lesion", "method"):
        require(isinstance(row.get(field), dict), f"candidate {key} is missing {field}")
    for field in ("binding", "batch_id", "round_id", "engineering_only"):
        require(row.get(field) == manifest[field], f"candidate {key} does not belong to this {field}")
    require(type(row.get("engineering_only")) is bool, f"candidate {key} is missing its true task mode")
    run = runs.get(row.get("run_id"))
    require(run is not None, f"candidate {key} refers to an unbound generation run")
    original, candidate, lesion, method = (row[field] for field in ("original", "candidate", "lesion", "method"))
    baseline = run.get("baseline")
    for field in ("material_id", "tendency_id", "batch_id", "round_id"):
        require(row.get(field) == run.get(field), f"candidate {key} differs from its generation run {field}")
    window = row.get("display_window")
    require(isinstance(window, list) and len(window) == 2 and all(is_number(value) for value in window) and window[0] < window[1]
            and isinstance(baseline, dict) and original.get("slice") == baseline.get("slice")
            and original.get("overlay") == baseline.get("overlay") and row.get("allowed_region") == baseline.get("region_masks")
            and row.get("display_window") == baseline.get("display_window"),
            f"candidate {key} does not bind the same source assets and display as its generation run")
    for candidate_field, run_field in (("name", "method"), ("seed", "seed"), ("parameters", "parameters")):
        require(method.get(candidate_field) == run.get(run_field), f"candidate {key} generation method differs from its run")
    controls = method.get("candidate_controls_rc")
    require(isinstance(run.get("parameters"), dict) and is_count(run["parameters"].get("margin_px"))
            and isinstance(controls, list) and bool(controls)
            and all(isinstance(point, list) and len(point) == 2 and all(is_number(value) for value in point) for point in controls)
            and is_digest(candidate.get("content_sha256")) and is_digest(original.get("sha256")),
            f"candidate {key} is missing native generation inputs or asset digests")
    run_body = {"binding": row["binding"], "material": row["material_id"], "source": original["sha256"],
                "tendency": row["tendency"].get("version"), "lesion": run.get("lesion_id"), "method": run["method"],
                "seed": run["seed"], "settings": run["parameters"], "batch_id": row["batch_id"], "round_id": row["round_id"]}
    localization = original.get("localization")
    if isinstance(localization, dict):
        run_body["source"] = localization.get("source_sha256")
        run_body["localization_prediction_sha256"] = localization.get("prediction_sha256")
    require(canonical_digest(run_body) == run["run_id"] and canonical_digest({"run": run["run_id"], "positions": controls}) == key,
            f"candidate {key} or its generation run ID does not match its native binding")
    require(is_text(lesion.get("id")) and is_text(lesion.get("localization_source")),
            f"candidate {key} lacks lesion or annotation provenance")
    return run


def _native_tendencies(manifest, authority, candidates):
    summaries = index_rows(manifest.get("tendencies"), "tendency_id", "T3 tendency summaries")
    require(summaries.keys() == authority.tendencies.keys(), "T3 summaries differ from the bound selected tendencies")
    counts = Counter(candidate.get("tendency_id") for candidate in candidates.values())
    for key, row in summaries.items():
        require(is_count(row.get("candidate_count")) and row["candidate_count"] == counts[key]
                and isinstance(row.get("reasons"), list) and all(is_text(reason) for reason in row["reasons"])
                and isinstance(row.get("zero_result_reasons"), list) and all(is_text(reason) for reason in row["zero_result_reasons"])
                and bool(row["zero_result_reasons"]) is (not counts[key]), f"inconsistent T3 tendency summary for {key}")
        imported = row.get("tendency")
        if imported is not None:
            require(isinstance(imported, dict) and all(imported.get(field) == value for field, value in authority.tendencies[key].items()),
                    f"T3 summary does not contain the bound complete tendency {key}")
    return summaries


def _source_reference(row, authority, facts, *, require_binding=True):
    original, lesion = row["original"], row["lesion"]
    material_kind = original.get("material_kind")
    require(material_kind in _MATERIAL_KINDS, f"unknown source material kind {material_kind}")
    if authority.purpose == "dispatch":
        require(material_kind != "synthetic", "synthetic material cannot enter a formal T2 generation handoff")
    elif authority.purpose == "preflight":
        require(material_kind == "synthetic", "preflight material must match the engineering fixture scope")
    if not authority.references:
        return {}, []
    material_id = row["material_id"]
    reference, identity = authority.references.get(material_id), original.get("t2_reference")
    if not require_binding and reference is None:
        return {}, ["source_reference_not_in_revised_tendency_scope"]
    require(isinstance(reference, dict) and isinstance(identity, dict)
            and all(identity.get(left) == reference.get(right) for left, right in
                    (("image_ref", "imageRef"), ("annotation_ref", "annotationRef"), ("cancer_type", "cancerType")))
            and all(is_text(reference.get(field)) for field in ("imageRef", "annotationRef", "cancerType", "lesionRef"))
            and str(reference.get("modality", "")).strip().upper() == "CT" and AXIAL_CT.fullmatch(str(reference.get("scope", "")).strip()),
            f"reference {material_id} does not identify the source image, annotation and modality confirmed in T2")
    bound_sha = reference.get("npzSha256")
    automatic = facts.get("automatic_localization")
    source_sha = automatic["source_sha256"] if automatic else original["sha256"]
    require(bound_sha is None or bound_sha == source_sha, f"source {material_id} has a different SHA-256 than the confirmed T2 reference")
    if automatic:
        scope = automatic["model"]["scope"]
        require(reference["annotationRef"] == automatic["annotation_ref"] and reference["cancerType"] == scope.get("cancer_type")
                and (reference["imageRef"] == automatic["image_ref"] or bound_sha == source_sha),
                f"automatic localization does not identify the confirmed T2 source {material_id}")
    reasons = []
    expected_spacing = reference.get("pixelSpacingMm")
    if expected_spacing is not None and facts["spacing_mm"] != expected_spacing:
        reasons.append("physical_scale_differs_from_confirmed_reference")
    if reference["lesionRef"] != lesion["id"]:
        reasons.append("target_differs_from_confirmed_reference")
    return reference, reasons


def _generation_record_differences(candidate, facts):
    differences = []
    field_groups = {
        "lesion": {key: key for key in ("source_diameter_mm", "candidate_diameter_mm", "source_area_mm2", "candidate_area_mm2",
                                       "source_area_pixels", "candidate_area_pixels")},
        "changes": {key: key for key in ("changed_image_pixels", "changed_target_mask_pixels", "outside_allowed_image_pixels",
                                         "outside_allowed_mask_pixels", "protected_image_pixels", "target_overlap_protected_pixels")}
                   | {"long_diameter_delta_mm": "diameter_delta_mm"},
    }
    for group, fields in field_groups.items():
        for reported_key, verified_key in fields.items():
            reported = (candidate.get(group) or {}).get(reported_key)
            verified = facts.get(verified_key)
            if reported is not None and (not is_number(reported) or verified is None
                                         or not math.isclose(reported, verified, rel_tol=1e-12, abs_tol=1e-10)):
                differences.append(f"{group}.{reported_key}")
    if candidate.get("unchanged") is not facts.get("unchanged_image"):
        differences.append("unchanged")
    return differences


def _facts_from_source(facts, row, reference):
    original = row["original"]
    provenance = original.get("provenance")
    if not isinstance(provenance, dict):
        provenance = {}
    slice_metadata = provenance.get("slice") or {}
    if not isinstance(slice_metadata, dict):
        slice_metadata = {}
    metadata_label = slice_metadata.get("target_label")
    if metadata_label is not None and metadata_label != row["lesion"]["source_label"]:
        facts["same_lesion"] = False
    facts.update({
        "slice_index": slice_metadata.get("axial_index_zero_based"),
        "case_id": provenance.get("case_id"),
        "modality": reference.get("modality") or ("CT" if original.get("material_kind") in _MATERIAL_KINDS[1:] else None),
        "cancer_type": reference.get("cancerType") or provenance.get("cancer_type"),
        "anatomical_site": reference.get("anatomicalSite") or provenance.get("anatomical_site"),
        "source_target_label_matches_provenance": metadata_label is None or metadata_label == row["lesion"]["source_label"],
        "matched_display_window": row.get("display_window"),
        "generation_record_discrepancies": _generation_record_differences(row, facts),
    })


def _observed_spatial_issues(facts, observation, requires_visual):
    failures, pending = [], []
    review = observation.get("neighboring_structures")
    if review is None:
        if requires_visual:
            pending.append("unannotated_neighboring_structures_unverified")
    elif review["status"] == "fail":
        failures.append("neighboring_structure_abnormality")
    elif review["status"] == "needs_review":
        pending.append("unannotated_neighboring_structures_unverified")
    if facts["automatic_localization"]:
        localization = observation.get("localization", {}).get("status")
        if localization == "fail":
            failures.append("automatic_localization_wrong_target")
        elif localization != "pass":
            pending.append("automatic_localization_requires_independent_target_review")
    facts["neighboring_structures_status"] = review["status"] if review else "pixel_and_label_protection_only"
    return failures, pending


def _review_candidate(root, manifest, row, run, generation, authority, source_record, observations, history=None):
    key, tendency_id = row["candidate_id"], row["tendency_id"]
    tendency = authority.tendencies[tendency_id]
    assets, facts, excluded, pending = inspect_pixels(root, manifest, row, run["parameters"]["margin_px"])
    reference, reference_issues = _source_reference(row, generation, facts)
    excluded.extend(reference_issues)
    if authority is not generation:
        revised_reference, revised_issues = _source_reference(row, authority, facts, require_binding=False)
        if revised_reference:
            reference = revised_reference
        excluded.extend(revised_issues)
    _facts_from_source(facts, row, reference)
    if row["lesion"]["id"] != run.get("lesion_id") or not facts["source_target_label_matches_provenance"]:
        facts["same_lesion"] = False
        excluded.append("target_differs_from_bound_source_lesion")
    observation = observations.get((key, tendency_id), {})
    requires_visual = generation.purpose == "dispatch" and facts.get("changed_permitted_neighbor_pixels", 0) > 0
    visual_failures, visual_pending = _observed_spatial_issues(facts, observation, requires_visual)
    excluded.extend(visual_failures)
    pending.extend(visual_pending)
    result = evaluate_tendency(tendency, authority.requirements, facts, observation, row["material_id"])
    differences = result["differences"]
    if manifest["purpose"] == "t2_capability_probe":
        pending.append("t3_capability_probe_only")
    if excluded:
        status = "excluded"
    elif differences:
        status = "rule_gap"
    elif result["failures"]:
        status = "excluded"
    elif pending or result["pending"]:
        status = "pending_review"
    else:
        status = "passed"
    # Membership follows the complete verified tendency on the current candidate.
    memberships = []
    if status == "passed":
        memberships.append({"tendency_id": tendency_id, "tendency_version": tendency["version"], "status": "pass"})
    for (_, other_id), other_observation in observations.items():
        if other_id == tendency_id:
            continue
        other = authority.tendencies[other_id]
        other_result = evaluate_tendency(other, authority.requirements, facts, other_observation, row["material_id"], candidate_membership=True)
        membership = "needs_review"
        whole = other_observation.get("whole_statement", {})
        if status == "passed" and not other_result["differences"] and whole:
            if other_result["failures"] or whole["candidate"] == "fail":
                membership = "fail"
            elif not other_result["pending"] and whole["candidate"] == "pass":
                membership = "pass"
        memberships.append({"tendency_id": other_id, "tendency_version": other["version"], "status": membership})
    candidate_text = result["candidate_text"]
    measurement_issues = []
    if candidate_text and (issue := caption_measurement_issue(candidate_text, facts)):
        measurement_issues.append(issue)
        candidate_text = None
    fragments = observation.get("caption_fragments", [])
    verified_fragments = []
    for item in fragments:
        issues = [issue for side in ("source", "candidate")
                  if (issue := caption_measurement_issue(item["original_text" if side == "source" else "candidate_text"], facts, side=side))]
        if issues:
            measurement_issues.extend(issues)
        else:
            verified_fragments.append(item)
    facts.update({
        "rule_checks": result["checks"],
        "verified_tendency_text": candidate_text if status == "passed" else None,
        "verified_finding_concepts": result["verified_concepts"] if status == "passed" else [],
        "verified_tendency_matches": memberships,
        "verified_caption_fragments": verified_fragments if status == "passed" else [],
        "caption_measurement_disagreements": len(fragments) - len(verified_fragments),
        "caption_measurement_issues": list(dict.fromkeys(measurement_issues)),
    })
    reasons = list(dict.fromkeys([*excluded, *(gap["code"] for gap in differences), *result["failures"], *pending, *result["pending"]]))
    return {
        "candidate_id": key, "tendency_id": tendency_id, "material_id": row["material_id"],
        "tendency_version": tendency["version"], "status": status, "reasons": reasons,
        "facts": facts, "generation_binding": generation.binding, "review_binding": authority.binding,
        "review_rule_source": source_record,
        "original": row["original"], "candidate": row["candidate"], "lesion": row["lesion"],
        "tendency": row["tendency"], "reviewed_tendency": tendency, "allowed_region": row["allowed_region"],
        "assets": assets, "run_id": run["run_id"], "method": row["method"], "confirmed_reference": reference,
        "observations": list(observations.values()),
        "rule_differences": differences, "history": history or [],
    }


def _feedback(review):
    generation, binding = review["generation_binding"], review["review_binding"]
    tendency, differences = review["reviewed_tendency"], review["rule_differences"]
    if review["status"] != "rule_gap" or not differences:
        return None
    info = {"candidate_id": review["candidate_id"], "tendency_id": tendency["id"],
            "original_text": tendency["original_text"], "generation_binding": generation, "review_binding": binding,
            "differences": differences}
    report_ref = "t4-rule-feedback:" + canonical_digest(info)
    t2_request = None
    if generation.get("run_id") and binding.get("run_id"):
        t2_request = {
            "revision": binding["config_revision"], "generationRunId": generation["run_id"], "reviewedRunId": binding["run_id"],
            "candidateRef": review["candidate_id"], "reportRef": report_ref, "tendencyId": tendency["id"],
            "originalText": tendency["original_text"], "rulesVersion": binding["rules_version"],
            "difference": "\n".join(dict.fromkeys(item["difference"] for item in differences)),
        }
        rule_ids = {entry["rule_id"] for entry in differences}
        if len(rule_ids) == 1 and None not in rule_ids:
            t2_request["ruleId"] = rule_ids.pop()
    return {**info, "task_id": binding["task_id"], "report_ref": report_ref, "t2_request": t2_request}


def _without_bundle(binding):
    return {key: value for key, value in binding.items() if key != "bundle_digest"}


def _previous_reviews(path, manifest, manifest_sha, candidates):
    report = read_document(path)
    require(report.get("schema_version") == REPORT_SCHEMA and report.get("manifest_sha256") == manifest_sha
            and all(report.get(key) == manifest[key] for key in ("task_id", "batch_id", "round_id", "binding")),
            "previous screening report does not bind this generation manifest, task and round")
    previous = index_rows(report.get("reviews"), "candidate_id", "previous T4 reviews")
    require(previous.keys() == candidates.keys(), "previous T4 report does not contain the same candidates")
    for key, review in previous.items():
        candidate = candidates[key]
        require(review.get("generation_binding") == manifest["binding"] and review.get("tendency_id") == candidate["tendency_id"]
                and all(review.get(field) == candidate[field] for field in ("candidate", "original", "lesion", "tendency", "allowed_region"))
                and review.get("status") in _CANDIDATE_STATUSES and isinstance(review.get("review_binding"), dict)
                and isinstance(review.get("history"), list) and isinstance(review.get("facts"), dict)
                and isinstance(review.get("reasons"), list) and isinstance(review.get("reviewed_tendency"), dict)
                and isinstance(review.get("rule_differences"), list) and isinstance(review.get("observations"), list),
                f"previous T4 review {key} does not bind this candidate")
    return report, previous


def _feedback_rechecks(previous, manifest, authority):
    snapshot = authority.snapshot
    refs = snapshot.get("feedback_refs", [])
    resolutions = index_rows(snapshot["confirmed_values"].get("feedbackResolutions", []), "feedbackId", "confirmed T2 feedback resolutions")
    rechecks = {}
    for record in snapshot.get("feedback_reports", []):
        key = record.get("candidate_ref")
        prior = previous.get(key)
        item = _feedback(prior) if prior and prior.get("status") == "rule_gap" else None
        if item is None or record.get("report_ref") != item["report_ref"]:
            continue
        resolution = resolutions.get(record.get("id"), {})
        item_version = item["review_binding"]
        new_tendency = authority.tendencies.get(item["tendency_id"])
        old_tendency = prior["reviewed_tendency"]
        require(record.get("task_id") == manifest["task_id"] and record.get("tendency_id") == item["tendency_id"]
                and record.get("original_text") == item["original_text"] and record.get("id") in refs and is_text(resolution.get("text"))
                and record.get("generation_binding") == _without_bundle(manifest["binding"])
                and record.get("reviewed_binding") == _without_bundle(item_version)
                and type(record.get("draft_revision")) is int and record["draft_revision"] <= authority.binding["config_revision"]
                and authority.binding["config_revision"] > item_version["config_revision"]
                and authority.binding["rules_version"] != item_version["rules_version"] and new_tendency is not None
                and new_tendency["source"].get("sourceRef") == old_tendency["source"].get("sourceRef")
                and new_tendency["original_text"] == old_tendency["original_text"] and new_tendency["rules"] != old_tendency["rules"],
                f"confirmed T2 revision does not resolve and bind the earlier rule feedback for candidate {key}")
        rechecks[key] = {"feedback_id": record["id"], "feedback_ref": item["report_ref"], "resolution": resolution["text"]}
    require(bool(rechecks), "recheck requires confirmed T2 feedback and a resolution bound to this old candidate")
    return rechecks


def _recheck_result(review, record):
    status = review["status"]
    if review["rule_differences"]:
        outcome = "difference_remains"
    elif status == "pending_review":
        outcome = "needs_review"
    else:
        outcome = "rules_aligned"
    identity = {key: review[key] for key in ("candidate_id", "generation_binding", "review_binding", "status", "reasons", "observations", "rule_differences")}
    return {**record, "candidate_id": review["candidate_id"], "generation_binding": review["generation_binding"],
            "review_binding": review["review_binding"], "screening_status": status,
            "t2_report": {
                "reportRef": "t4-rule-recheck:" + canonical_digest([record, identity]), "outcome": outcome,
                "notes": "复核结论 " + status + ("，依据 " + "、".join(review["reasons"]) if review["reasons"] else "。"),
            }}


def _summaries(native, generation, review, rechecked_ids):
    result = []
    for key, row in native.items():
        old = generation.tendencies[key]
        current = review.tendencies[key] if key in rechecked_ids else old
        result.append({
            **row, "id": key, "version": old["version"], "tendency_version": old["version"],
            "source": old["source"], "tendency": old, "original_text": old["original_text"], "adopted_text": old["adopted_text"],
            "rules": current["rules"], "distribution": [rule for rule in current["rules"] if rule.get("kind") == "batch_share"],
            "review_tendency_version": current["version"],
        })
    return result


def _bound_observations(items, row, authority):
    for (_, tendency_id), item in items.items():
        tendency = authority.tendencies.get(tendency_id)
        require(tendency is not None, "observation names a tendency outside the applicable confirmed rules")
        verify_observation(item, row, tendency, authority.binding["rules_version"])
    return items


def _historical_authority(record, binding, generation, source, cache):
    if binding == generation.binding:
        return generation, source
    key = canonical_digest(binding)
    if key not in cache:
        authority = archived_review_authority(record, binding)
        require(authority.binding["task_id"] == generation.binding["task_id"]
                and authority.binding["config_id"] == generation.binding["config_id"]
                and authority.engineering_only is generation.engineering_only,
                "historical T2 review does not belong to the generation task and configuration")
        cache[key] = authority, record
    return cache[key]


def screen_round(manifest_path, *, observations=None, revised_rule_source=None, previous_report=None):
    """Read one T3 manifest, optionally applying a confirmed T2 feedback revision to the same candidates."""
    manifest_path = Path(manifest_path).resolve()
    root = manifest_path.parent
    raw = read_bytes(manifest_path)
    manifest_sha = sha256(raw).hexdigest()
    manifest = read_json(raw, str(manifest_path))
    require(manifest.get("schema_version") == MANIFEST_SCHEMA, f"expected {MANIFEST_SCHEMA}")
    purpose = manifest.get("purpose")
    require(purpose in _MANIFEST_PURPOSES and type(manifest.get("engineering_only")) is bool and is_digest(manifest.get("materials_digest"))
            and "round_id" in manifest and "batch_id" in manifest, "manifest lacks a valid round, materials digest or task mode")
    batch_id, round_id = manifest["batch_id"], manifest["round_id"]
    require((is_text(batch_id) and is_text(round_id)) if purpose == "batch_round" else (batch_id is None and round_id is None),
            "T3 batch rounds and independent comparisons require distinct native round identities")
    generation, source_record = generation_authority(manifest, root)
    require(generation.purpose != "dispatch" or purpose == "batch_round", "formal T2 dispatch requires a native T3 batch round")
    candidates = index_rows(manifest.get("candidates"), "candidate_id", "T3 candidates")
    runs = index_rows(manifest.get("runs"), "run_id", "T3 generation runs")
    require(is_count(manifest.get("candidate_count")) and manifest["candidate_count"] == len(candidates)
            and (purpose != "batch_round" or len(candidates) <= generation.candidate_limit),
            "T3 candidate count disagrees with the manifest or the confirmed batch cap")
    summaries = _native_tendencies(manifest, generation, candidates)
    for key, candidate in candidates.items():
        expected = generation.tendencies.get(candidate.get("tendency_id"))
        native = candidate.get("tendency")
        require(expected is not None and isinstance(native, dict) and all(native.get(field) == value for field, value in expected.items()),
                f"candidate {key} does not carry the complete bound tendency and source")
    require(revised_rule_source is None or previous_report is not None, "a revised T2 source requires the previous T4 report")
    require(previous_report is None or revised_rule_source is not None or observations is not None,
            "same-rule review requires additional independent observations")
    review_authority, review_source = generation, source_record
    prior_report, previous, rechecks, authority_cache = {}, {}, {}, {}
    if previous_report is not None:
        prior_report, previous = _previous_reviews(previous_report, manifest, manifest_sha, candidates)
    if revised_rule_source is not None:
        require(generation.purpose in ("preflight", "dispatch"), "only T2-bound generation candidates can be rechecked after rule feedback")
        review_authority, review_source = revised_authority(revised_rule_source, generation)
        rechecks = _feedback_rechecks(previous, manifest, review_authority)
    elif previous:
        review_authority, review_source = _historical_authority(
            prior_report.get("review_rule_source"), prior_report.get("review_binding"), generation, source_record, authority_cache,
        )
    observations = read_observations(observations)
    by_candidate = {key: {} for key in candidates}
    for (candidate_id, tendency_id), item in observations.items():
        require(candidate_id in candidates, "observation names a candidate outside the screened round")
        if previous_report is not None:
            applicable = candidate_id in rechecks if revised_rule_source is not None else previous[candidate_id]["status"] == "pending_review"
            require(applicable, "observation names a candidate outside the approved recheck or pending review")
        by_candidate[candidate_id][candidate_id, tendency_id] = item
    require(previous_report is None or revised_rule_source is not None or bool(observations),
            "same-rule review received no additional independent observations")
    reviews, recheck_results = [], []
    for key, candidate in candidates.items():
        run = _verify_run(candidate, runs, manifest)
        incoming = by_candidate[key]
        old = previous.get(key)
        if old is None:
            bound = _bound_observations(incoming, candidate, generation)
            reviews.append(_review_candidate(root, manifest, candidate, run, generation, generation, source_record, bound))
            continue
        old_authority, old_source = _historical_authority(
            old.get("review_rule_source"), old["review_binding"], generation, source_record, authority_cache,
        )
        before = read_observations({"schema_version": OBSERVATION_SCHEMA, "observations": old["observations"]})
        bound_before = _bound_observations(before, candidate, old_authority)
        replay = _review_candidate(root, manifest, candidate, run, generation, old_authority, old_source, bound_before, old["history"])
        require(all(replay[field] == old.get(field) for field in ("status", "reasons", "facts", "rule_differences", "reviewed_tendency")),
                f"previous T4 result for candidate {key} does not reproduce from its rules and evidence")
        if key not in rechecks and not incoming:
            reviews.append(replay)
            continue
        history = [*old["history"], {field: value for field, value in replay.items() if field != "history"}]
        if key in rechecks:
            bound = _bound_observations(incoming, candidate, review_authority)
            review = _review_candidate(root, manifest, candidate, run, generation, review_authority, review_source, bound, history)
            recheck_results.append(_recheck_result(review, rechecks[key]))
        else:
            bound = _bound_observations({**bound_before, **incoming}, candidate, old_authority)
            review = _review_candidate(root, manifest, candidate, run, generation, old_authority, old_source, bound, history)
        reviews.append(review)
    replenishment = manifest.get("replenishment") or None
    require(replenishment is None or isinstance(replenishment, dict), "invalid T3 replenishment evidence")
    round_number = manifest.get("round_number")
    require(round_number is None or (is_count(round_number) and round_number > 0), "invalid T3 round number")
    material_available = (replenishment or {}).get("batch_material_available")
    require(material_available is None or type(material_available) is bool, "invalid T3 material availability")
    mode = {"engineering_example": "engineering", "preflight": "preflight", "dispatch": "formal", "review": "capability_probe"}[generation.purpose]
    if purpose == "t2_capability_probe":
        mode = "capability_probe"
    return {
        "schema_version": REPORT_SCHEMA, "task_id": manifest["task_id"], "batch_id": batch_id, "round_id": round_id,
        "binding": generation.binding, "review_binding": review_authority.binding, "engineering_only": generation.engineering_only,
        "purpose": purpose, "rule_purpose": generation.purpose, "mode": mode,
        "target_count": generation.target_count, "candidate_limit": generation.candidate_limit,
        "materials_digest": manifest["materials_digest"], "round_number": round_number,
        "batch_material_available": material_available, "replenishment": replenishment,
        "parent_round_id": (replenishment or {}).get("parent_round_id"),
        "parent_manifest_sha256": (replenishment or {}).get("parent_manifest_sha256"),
        "manifest_path": str(manifest_path), "manifest_sha256": manifest_sha,
        "rule_source": source_record, "review_rule_source": review_source, "reading_output": generation.reading_output,
        "tendencies": _summaries(summaries, generation, review_authority,
                                {item["tendency_id"] for item in reviews if item["review_binding"] == review_authority.binding}),
        "candidate_count": len(candidates), "review_counts": {status: sum(row["status"] == status for row in reviews) for status in _CANDIDATE_STATUSES},
        "skipped": manifest.get("skipped", []), "reviews": reviews, "rechecks": recheck_results,
        "rule_feedback": [item for review in reviews if (item := _feedback(review)) is not None],
    }
