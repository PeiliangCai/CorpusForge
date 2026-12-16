"""Return a version-bound, independently checked T3 method probe to T2."""

from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import json
from math import isclose
from pathlib import Path
from tempfile import TemporaryDirectory

from .io import InputError, file_digest, write_bytes, write_json
from .localization import resolve_localizations
from .materials import auto_localization_authorization_purpose, load_materials, match
from .pipeline import METHODS, SPACING_NEXT_ACTION, handoff, run_search
from .rules import load_t2_capability_rules
from .verify import independent_diameter_mm, verify_handoff


SCHEMA = "t3-t2-capability-report-1"
PROBE_PURPOSE = "t2_capability_probe"


def _t2_bounds(variable, run):
    if "controls_rc" not in run:
        return None
    controls = run["controls_rc"]
    return {
        "symbol_id": variable["symbolId"], "t2_domain": variable["domain"], "effective_domain": "integer",
        "parameterization": "absolute_control_positions", "coordinate_order": "row_then_column_for_each_control",
        "units": "pixels", "controls_rc": controls,
        "parameters": {
            variable["coordinateCountSymbolId"]: 2 * len(controls),
            variable["lowerSymbolId"]: [value for point in run["control_min_rc"] for value in point],
            variable["upperSymbolId"]: [value for point in run["control_max_rc"] for value in point],
        },
        "region_masks_sha256": run["baseline"]["region_masks"]["sha256"],
    }


def _case_material(material):
    if material is None:
        return None
    spacing = material.data.spacing_mm
    localized = {"automatic_localization": material.localization} if material.localization else {}
    return {
        "slice_sha256": material.data.sha256, "kind": material.record["material_kind"],
        "modality": material.record["modality"], "scope": material.record["scope"],
        "shape_rc": list(material.data.image.shape), "pixel_spacing_mm": list(spacing) if spacing is not None else None,
        "annotation_source": material.record.get("annotation_source"), "provenance": material.provenance,
        "t2_reference": material.record.get("t2_reference"),
        **localized,
    }


def _find_source(material, name, tendency, rule_set, view, lesion_id):
    if view["modelValid"] is not True:
        return None, ["t2_model_invalid", *tendency.blocked], []
    if tendency.blocked:
        return None, list(tendency.blocked), []
    if name is None:
        return None, ["t2_reference_missing"], []
    if material is None:
        return None, ["material_unavailable"], []
    kind = material.record["material_kind"]
    if rule_set.engineering_only and kind == "annotated_axial_ct":
        return None, ["fixture_capability_requires_synthetic_material"], []
    if not rule_set.engineering_only and kind == "synthetic":
        return None, ["review_capability_requires_annotated_ct_material"], []
    observations = []
    lesion, reasons = match(material, tendency, rule_set, lesion_id, failed_findings=observations)
    return lesion, reasons, observations


def _finish_case(case, run, verified):
    case["trial"]["independent_readback"] = verified
    if run.get("evaluations", 0) == 0:
        case["reasons"] = [run.get("reason", "probe_not_run")]
    elif (case["trial"].get("source_diameter_matches_generation") is False
          or any(not row["matches_generation_record"] or not row["spatial_checks_pass"] or row["passes_numeric_rules"] is False
                 for row in verified)):
        case["reasons"] = ["independent_probe_readback_failed"]
    else:
        changed = [row for row in verified if not row["unchanged_image"]]
        if not changed:
            case["status"] = "no_feasible_candidate_within_budget"
            case["reasons"] = [run.get("reason", "unchanged_proposals_only")]
        else:
            case["status"] = ("numeric_candidate_found" if any(row["passes_numeric_rules"] is True for row in changed)
                              else "candidate_pending_independent_review")
            case["independent_finding_review_pending"] = any(row["unresolved_visual_rule_ids"] for row in changed)


def capability_report(t2_handoff, materials_path, output, *, purpose, expected_binding=None, reference_id=None,
                      tendency_id=None, lesion_id=None, method, seed, settings, localization_approval=None,
                      localization_approval_sha256=None):
    if method not in METHODS or type(seed) is not int or seed < 0:
        raise InputError("probe method must be registered and seed must be a non-negative integer")
    materials_path = Path(materials_path).resolve()
    manifest_sha = file_digest(materials_path)
    materials, materials_digest = load_materials(materials_path, allow_missing_spacing=True)
    if file_digest(materials_path) != manifest_sha:
        raise InputError("the material manifest changed while it was being checked")
    source_bytes = Path(t2_handoff).read_bytes()
    source_sha = sha256(source_bytes).hexdigest()
    cases = []
    with TemporaryDirectory(prefix="t3-capability-") as temp:
        root = Path(temp)
        bundle_path = root / "t2-handoff.json"
        write_bytes(bundle_path, source_bytes)
        rule_set, t2_view = load_t2_capability_rules(bundle_path, purpose=purpose, expected_binding=expected_binding)
        localization_purpose = auto_localization_authorization_purpose(
            rule_set.purpose, rule_set.engineering_only or t2_view["purpose"] != "review",
        )
        materials, materials_digest = resolve_localizations(
            materials, materials_digest, purpose=localization_purpose, tendencies=rule_set.tendencies,
            path=localization_approval, expected_sha256=localization_approval_sha256,
        )
        by_material = {material.id: material for material in materials}
        if reference_id is not None and reference_id not in (by_material.keys() | rule_set.references.keys()):
            raise InputError(f"unknown material or T2 reference id {reference_id}")
        tendencies = [row for row in rule_set.tendencies if tendency_id is None or row.id == tendency_id]
        if not tendencies:
            raise InputError(f"unknown tendency id {tendency_id}")
        model = t2_view["model"]
        variable, = model["decisionVariables"]
        reference_checks = {row["tendencyId"]: {ref["id"]: ref for ref in row.get("referenceChecks", [])}
                            for row in model["tendencies"]}
        runs, candidates, trials = [], [], []
        for tendency in tendencies:
            configured = [ref["id"] for ref in rule_set.references.values() if tendency.id in ref.get("applicableTendencyIds", [])]
            names = [reference_id] if reference_id is not None else (configured or [None])
            for name in names:
                material = by_material.get(name)
                reference = rule_set.references.get(name)
                lesion, reasons, observations = _find_source(material, name, tendency, rule_set, t2_view, lesion_id)
                case = {
                    "tendency": tendency.handoff(), "reference_id": name, "t2_reference": reference,
                    "t2_reference_check": reference_checks[tendency.id].get(name), "material": _case_material(material),
                    "status": "unavailable", "reasons": reasons, "source_lesion": None, "decision_variable": None, "trial": None,
                }
                cases.append(case)
                if "source_spacing_missing" in reasons:
                    case["next_action"] = SPACING_NEXT_ACTION
                elif reasons and material is not None and material.localization:
                    case["next_action"] = "supply_independent_lesion_annotation_or_skip"
                if observations:
                    case["source_observations"] = observations
                if lesion is None:
                    continue
                case["source_lesion"] = {"id": lesion.id, "label": lesion.label, "observation": lesion.findings[tendency.id]}
                run, proposals = run_search(root, materials_path, rule_set, material, tendency, lesion,
                                            method=method, seed=seed, settings=settings)
                runs.append(run)
                candidates.extend(proposals)
                case["decision_variable"] = _t2_bounds(variable, run)
                case["trial"] = {key: run[key] for key in ("run_id", "evaluations", "interval_mm", "objective", "proposal_counts",
                                                          "invalid_warp_reasons", "candidate_count", "changed_candidate_count",
                                                          "effective_alpha", "initial_microscale_radius_rc", "diagnostic") if key in run}
                if run["evaluations"] and tendency.requires_diameter_measurement:
                    measured = independent_diameter_mm(material.data.labels == lesion.label, material.data.spacing_mm)
                    case["trial"]["source_diameter_mm"] = measured
                    case["trial"]["source_diameter_matches_generation"] = isclose(measured, run["baseline"]["diameter_mm"], abs_tol=1e-10)
                trials.append((case, run, proposals))
        if trials:
            manifest = handoff(rule_set, materials_digest, purpose=PROBE_PURPOSE, runs=runs, candidates=candidates, skipped=[])
            manifest["rule_source"] = {"path": bundle_path.name, "sha256": source_sha}
            localization = [material.localization for material in materials
                            if material.localization and material.localization["status"] == "localized"]
            if localization:
                manifest["automatic_localization"] = localization
            manifest_path = root / "probe.json"
            write_json(manifest_path, manifest)
            verified = {row["candidate_id"]: row for row in verify_handoff(manifest_path)["assessments"]}
            for case, run, proposals in trials:
                observations = []
                for candidate in proposals:
                    check = verified[candidate["candidate_id"]].copy()
                    del check["eligible_for_simulated_selection"]
                    check["content_sha256"] = candidate["candidate"]["content_sha256"]
                    check["candidate_controls_rc"] = candidate["method"]["candidate_controls_rc"]
                    if "automatic_localization" in check:
                        localized = check["automatic_localization"].copy()
                        for artifact in ("raw_slice", "label_artifact"):
                            localized[artifact] = {"sha256": localized[artifact]["sha256"]}
                        check["automatic_localization"] = localized
                    observations.append(check)
                _finish_case(case, run, observations)
    report = {
        "schema_version": SCHEMA, "producer": "T3", "purpose": PROBE_PURPOSE,
        "binding": rule_set.binding, "engineering_only": rule_set.engineering_only,
        "t2_handoff": {"purpose": purpose, "sha256": source_sha, "model_valid": t2_view["modelValid"],
                       "capability_status": t2_view["capabilityStatus"], "generation_ready": t2_view["generationReady"],
                       "diagnostics": t2_view["diagnostics"]},
        "materials": {"manifest_sha256": manifest_sha, "manifest_and_source_digest": materials_digest},
        "settings": {"method": method, "seed": seed, **asdict(settings)},
        "dispatch_authorized": False, "counts_toward_candidate_limit": False, "independent_finding_review_performed": False,
        "outcomes": dict(Counter(row["status"] for row in cases)), "cases": cases,
    }
    payload = (json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    digest = sha256(payload).hexdigest()
    path = Path(output) / f"capability-{digest}.json"
    write_bytes(path, payload)
    write_bytes(path.with_suffix(".sha256"), f"{digest}  {path.name}\n".encode("ascii"))
    return path
