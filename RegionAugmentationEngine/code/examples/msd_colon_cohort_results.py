"""Aggregate and compare the archived MSD Colon engineering trials."""

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from region_augmentation.io import canonical_digest, file_digest, load_json
from region_augmentation.pipeline import METHODS


SEEDS = (11, 23, 37)
BUDGET = 60
PROPOSAL_KEYS = ("proposals", "invalid_warp", "non_target_abnormal", "measured", "unchanged_image",
                 "numeric_feasible", "target_interval_failed")
VARIABLE_FIELDS = {"search_seconds", "elapsed_seconds", "cli_wall_seconds", "manifest_sha256"}


@dataclass(frozen=True)
class CaseEvidence:
    key: str
    source: dict
    manifest: dict
    audit: dict
    cli_wall_seconds: dict
    readback_written: bool
    failures: list


def _ratio(count, total):
    return {"numerator": count, "denominator": total}


def _pixel_changes(rows, measure, region_size):
    applicable = [(case, candidate) for case, candidate in rows if region_size(case.audit)]
    changes = [candidate[measure] for _, candidate in applicable]
    return {
        "candidates_with_changes": _ratio(sum(value > 0 for value in changes), len(applicable)),
        "changed_pixels": sum(changes),
        "examined_pixels": sum(region_size(case.audit) for case, _ in applicable),
        "maximum_changed_pixels_per_candidate": max(changes, default=None),
    }


def _review_candidates(rows, total):
    candidates = [row for _, row in rows]
    examined = len(candidates)
    distinct_arrays = {(case.source["case_id"], case.source["axial_index_zero_based"], row["tendency_id"], row["candidate_array_sha256"])
                       for case, row in rows}
    outside = lambda audit: audit["source_pixels"] - audit["allowed_pixels"]
    protected = lambda audit: audit["protected_pixels"]
    return {
        "independently_audited": _ratio(examined, total),
        "distinct_source_slice_tendency_and_array_contents": len(distinct_arrays),
        "same_image_and_annotation": _ratio(sum(row["same_image_and_labels"] for row in candidates), examined),
        "wrong_case_target_tendency_or_run": _ratio(sum(not row["correspondence_matches"] for row in candidates), examined),
        "numerical_tendency_interval_passes": _ratio(sum(row["passes_numeric_interval"] for row in candidates), examined),
        "spatial_checks_pass": _ratio(sum(row["spatial_checks_pass"] for row in candidates), examined),
        "non_target_annotation_mismatches": _ratio(sum(row["other_lesion_label_mismatch_pixels"] > 0 for row in candidates), examined),
        "max_non_target_annotation_mismatch_pixels": max((row["other_lesion_label_mismatch_pixels"] for row in candidates), default=None),
        "outside_allowed_image": _pixel_changes(rows, "outside_allowed_image_pixels", outside),
        "outside_allowed_annotation": _pixel_changes(rows, "outside_allowed_mask_pixels", outside),
        "protected_image": _pixel_changes(rows, "protected_image_pixels", protected),
        "protected_annotation": _pixel_changes(rows, "protected_annotation_pixels", protected),
        "target_overlap_with_protected_region": _pixel_changes(rows, "target_overlap_protected_pixels", protected),
        "complete_tendency_compliance_rate": None,
        "complete_tendency_review_status": "not_evaluated",
        "clinical_review_status": "not_evaluated",
    }


def aggregate(cases, *, method=None, seed=None):
    runs = [(case, run) for case in cases for run in case.manifest.get("runs", ())
            if (method is None or run["method"] == method) and (seed is None or run["seed"] == seed)]
    run_ids = {run["run_id"] for _, run in runs}
    returned = [(case, candidate) for case in cases for candidate in case.audit.get("candidates", ())
                if candidate["run_id"] in run_ids]
    proposals, geometry_rejections, zero_run_reasons = Counter(), Counter(), Counter()
    for _, run in runs:
        proposals.update(run.get("proposal_counts", {}))
        geometry_rejections.update(run.get("invalid_warp_reasons", {}))
        if not run["candidate_count"]:
            zero_run_reasons[run["reason"]] += 1
    expected_runs = len(cases) * (1 if method else len(METHODS)) * (1 if seed is not None else len(SEEDS))
    returned_cases = {case.key for case, run in runs if run["candidate_count"]}
    evaluated = sum(run["evaluations"] for _, run in runs)
    candidate_count = sum(run["candidate_count"] for _, run in runs)
    return {
        "case_count": len(cases),
        "cases_with_returns": _ratio(len(returned_cases), len(cases)),
        "case_keys_with_returns": [case.key for case in cases if case.key in returned_cases],
        "case_keys_without_returns": [case.key for case in cases if case.key not in returned_cases],
        "runs_with_returns": _ratio(sum(run["candidate_count"] > 0 for _, run in runs), len(runs)),
        "run_count": len(runs),
        "planned_run_count": expected_runs,
        "function_evaluations": evaluated,
        "planned_function_evaluations": expected_runs * BUDGET,
        "returned_candidates": candidate_count,
        "changed_candidates_in_manifest": sum(run["changed_candidate_count"] for _, run in runs),
        "proposal_counts": {key: proposals[key] for key in PROPOSAL_KEYS},
        "proposal_rates": {key: _ratio(proposals[key], evaluated) for key in PROPOSAL_KEYS if key != "proposals"},
        "geometry_rejection_reasons": dict(geometry_rejections),
        "zero_result_runs_by_reason": dict(zero_run_reasons),
        "skipped_sources_by_reason": dict(Counter(reason for case in cases for skip in case.manifest.get("skipped", ())
                                                  for reason in skip["reasons"])),
        "independent_candidate_checks": _review_candidates(returned, candidate_count),
        "search_seconds": sum(run.get("search_seconds", 0.0) for _, run in runs),
        "elapsed_seconds": sum(run["elapsed_seconds"] for _, run in runs),
    }


def summarize_case(case, *, primary):
    audit = case.audit
    runs = case.manifest.get("runs", ())
    audited = {row["run_id"]: row for row in audit.get("candidates", ())}
    run_fields = ("method", "seed", "run_id", "evaluations", "proposal_counts", "invalid_warp_reasons",
                  "candidate_count", "changed_candidate_count", "reason", "diagnostic", "search_seconds", "elapsed_seconds")
    candidate_fields = ("candidate_id", "candidate_diameter_mm", "diameter_delta_mm", "target_area_mm2",
                        "target_contour_pixels", "target_mask_dice", "target_contour_intersection_pixels",
                        "passes_numeric_interval", "check_failures")
    trials = []
    for run in runs:
        row = {key: run[key] for key in run_fields if key in run}
        candidate = audited.get(run["run_id"])
        row["audited_candidate"] = {key: candidate[key] for key in candidate_fields} if candidate else None
        trials.append(row)
    prefix = f"cases/{case.key}"
    return {
        "included_in_primary": primary,
        "source": case.source,
        "target": audit.get("source_target"),
        "identity_baseline": {
            "diameter_mm": audit.get("original_diameter_mm"),
            "passes_numeric_interval": audit.get("original_in_interval"),
            "endpoints_ras_mm": audit.get("original_endpoints_ras_mm"),
        },
        "allowed_pixels": audit.get("allowed_pixels"),
        "protected_pixels": audit.get("protected_pixels"),
        "protected_pixels_in_target_margin_before_exclusion": audit.get("protected_pixels_in_target_margin_before_exclusion"),
        "audit_status": audit.get("audit_status", "failed"),
        "case_failures": case.failures,
        "manifest": f"{prefix}/comparison/manifest.json" if case.manifest else None,
        "readback": f"{prefix}/comparison/readback.json" if case.readback_written else None,
        "audit": f"{prefix}/audit.json",
        "comparison_image": f"{prefix}/comparison.png" if audit.get("preview") else None,
        "cli_wall_seconds": case.cli_wall_seconds,
        "totals": aggregate([case]),
        "methods": {method: aggregate([case], method=method) for method in METHODS},
        "trials": trials,
    }


def _stable_fields(value):
    if isinstance(value, dict):
        return {key: _stable_fields(field) for key, field in value.items() if key not in VARIABLE_FIELDS}
    if isinstance(value, list):
        return [_stable_fields(field) for field in value]
    return value


def _normalized_comparison(first, replay):
    digests = {"first": canonical_digest(_stable_fields(load_json(first))),
               "replay": canonical_digest(_stable_fields(load_json(replay)))}
    return {**digests, "match": digests["first"] == digests["replay"]}


def _archived_files(case_dir):
    paths = [case_dir / "comparison.png", case_dir / "comparison/readback.json"]
    for folder in ("input", "comparison/assets", "comparison/rules"):
        paths.extend((case_dir / folder).glob("*"))
    return {str(path.relative_to(case_dir)): file_digest(path) for path in sorted(paths) if path.is_file()}


def _candidate_hashes(audit_path):
    return {row["candidate_id"]: {
        "arrays_sha256": row["candidate_array_sha256"],
        "npz_sha256": row["candidate_archive_sha256"],
    } for row in load_json(audit_path).get("candidates", ())}


def compare_repetitions(first_root, replay_root, case_keys):
    first_root, replay_root = Path(first_root), Path(replay_root)
    comparison = _normalized_comparison(first_root / "summary.json", replay_root / "summary.json")
    cases = {}
    for key in case_keys:
        first, replay = first_root / "cases" / key, replay_root / "cases" / key
        first_manifest, replay_manifest = first / "comparison/manifest.json", replay / "comparison/manifest.json"
        first_audit, replay_audit = first / "audit.json", replay / "audit.json"
        manifest = _normalized_comparison(first_manifest, replay_manifest)
        audit = _normalized_comparison(first_audit, replay_audit)
        first_files, replay_files = _archived_files(first), _archived_files(replay)
        first_candidates, replay_candidates = _candidate_hashes(first_audit), _candidate_hashes(replay_audit)
        file_mismatches = sorted(path for path in first_files.keys() | replay_files.keys()
                                 if first_files.get(path) != replay_files.get(path))
        candidate_mismatches = sorted(candidate for candidate in first_candidates.keys() | replay_candidates.keys()
                                      if first_candidates.get(candidate) != replay_candidates.get(candidate))
        cases[key] = {
            "match": manifest["match"] and audit["match"] and not file_mismatches and not candidate_mismatches,
            "manifest_non_timing_fields": manifest,
            "audit_non_timing_fields": audit,
            "manifest_sha256_with_timing": {"first": file_digest(first_manifest), "replay": file_digest(replay_manifest)},
            "matching_candidate_array_and_npz_sha256": {candidate: hashes for candidate, hashes in first_candidates.items()
                                                       if candidate not in candidate_mismatches},
            "mismatched_candidate_hashes": {candidate: {"first": first_candidates.get(candidate), "replay": replay_candidates.get(candidate)}
                                            for candidate in candidate_mismatches},
            "matching_archived_file_sha256": {path: digest for path, digest in first_files.items() if path not in file_mismatches},
            "mismatched_archived_files": {path: {"first": first_files.get(path), "replay": replay_files.get(path)} for path in file_mismatches},
        }
    return {
        "matches": comparison["match"] and all(row["match"] for row in cases.values()),
        "compared_cases": len(cases),
        "compared_candidate_archives": sum(len(row["matching_candidate_array_and_npz_sha256"]) +
                                           len(row["mismatched_candidate_hashes"]) for row in cases.values()),
        "normalization_excludes_fields": sorted(VARIABLE_FIELDS),
        "summary_non_timing_fields": comparison,
        "cases": cases,
    }
