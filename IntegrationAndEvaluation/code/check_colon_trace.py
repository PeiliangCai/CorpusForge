"""Replay and verify the available stages of the annotated MSD colon CT integration."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
from contextlib import closing, suppress
from copy import deepcopy
from importlib.metadata import version
import json
from math import isclose
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

import numpy as np


REPO = Path(__file__).resolve().parents[2]
T3 = REPO / "RegionAugmentationEngine/code"
COLON = T3 / "evidence/msd-colon-219/input"
ENGINEERING = T3 / "evidence/engineering-2026-11-24/inputs"
sys.dont_write_bytecode = True
sys.path.insert(0, str(T3))

from region_augmentation.io import InputError, canonical_digest, file_digest, load_json, write_json
from region_augmentation.materials import CT_AXIAL_SCOPE, load_materials
from region_augmentation.rules import load_example_rules, load_t2_capability_rules, read_t2
from region_augmentation.verify import independent_diameter_mm, verify_handoff


SEARCH = ("--method", "mscea", "--seed", "11", "--budget", "60", "--population", "10")


def require(condition, message):
    if not condition:
        raise InputError(message)


def unique_index(rows, key):
    result = {row[key]: row for row in rows}
    require(len(result) == len(rows), f"duplicate {key} in trace records")
    return result


def relative_path(path):
    path = path.resolve()
    return str(path.relative_to(REPO) if path.is_relative_to(REPO) else path)


def invoke(*command):
    env = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run(list(map(str, command)), cwd=T3, env=env, capture_output=True, text=True, check=False)
    if result.returncode:
        raise InputError(f"{command[1]} failed ({result.returncode}): {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout.strip()


def trace_source(material, lesion, tendency):
    source = material.provenance
    require(isinstance(source, dict) and material.record["material_kind"] == "annotated_axial_ct"
            and material.record["modality"].upper() == "CT" and CT_AXIAL_SCOPE.fullmatch(material.record["scope"]),
            "expected annotated MSD axial CT with source provenance")
    case_id = source["case_id"]
    slice_info = source["slice"]
    axial = slice_info["axial_index_zero_based"]
    require(source["dataset"] == "Medical Segmentation Decathlon, Task10_Colon"
            and material.record.get("annotation_source") == "MSD Task10_Colon"
            and re.fullmatch(r"colon_\d+", case_id) and type(axial) is int and 0 <= axial < slice_info["source_shape_ijk"][2]
            and material.id == f"{case_id}-axial-{axial}", "source case or axial slice identity differs from the material")
    members = source["archive"]["members"]
    for kind, directory in (("image", "imagesTr"), ("label", "labelsTr")):
        entry = PurePosixPath(source["training_entry"][kind])
        require(entry.parts == (directory, f"{case_id}.nii.gz")
                and members[kind]["member_name"] == f"Task10_Colon/{entry}"
                and re.fullmatch(r"[0-9a-f]{64}", members[kind]["sha256"]),
                f"source case and {kind} volume metadata disagree")
    data = material.data
    require(data.sha256 == slice_info["sha256"] and tuple(slice_info["shape_rc"]) == data.image.shape
            and tuple(slice_info["spacing_mm_rc"]) == data.spacing_mm,
            "source NPZ digest, grid or spacing differs from the archived provenance")
    labels, counts = np.unique(data.labels, return_counts=True)
    components = {int(label): int(count) for label, count in zip(labels, counts) if label}
    require(lesion.label == slice_info["target_label"] and set(components) == {lesion.label, *slice_info["protected_labels"]}
            and list(components.values()) == slice_info["component_sizes_in_label_order"]
            and sum(components.values()) == slice_info["annotated_pixels"]
            and lesion.findings.get(tendency.id, {}).get("status") == "present",
            "source lesion label, annotation counts or source finding disagree")
    baseline = independent_diameter_mm(data.labels == lesion.label, data.spacing_mm)
    require(isclose(baseline, source["baseline_measurement"]["independent_diameter_mm"], rel_tol=0, abs_tol=1e-9)
            and tendency.interval_mm == tuple(source["prespecified_comparison"]["closed_interval_mm"]),
            "source diameter or requested engineering interval differs from the archived provenance")
    return {
        "material_id": material.id, "case_id": case_id, "axial_index_zero_based": axial,
        "dataset": source["dataset"], "license": source["license"], "slice_sha256": data.sha256,
        "provenance_digest": canonical_digest(source), "shape_rc": list(data.image.shape), "spacing_mm": list(data.spacing_mm),
        "source_volume_records": {kind: {key: members[kind][key] for key in ("member_name", "sha256")}
                                  for kind in ("image", "label")},
        "source_volume_verification": "archived_provenance_only",
        "lesion_id": lesion.id, "label": lesion.label, "target_pixels": components[lesion.label],
        "annotation_source": material.record["annotation_source"], "source_diameter_mm": baseline,
    }


def audit_round(path, rules, materials, materials_digest, *, expected_source=None):
    manifest = load_json(path)
    require(manifest["rule_purpose"] == "engineering_example" and manifest["engineering_only"] is True
            and (manifest["task_id"], manifest["binding"], manifest["target_count"],
                 manifest["cumulative_batch_candidate_limit"], manifest["materials_digest"])
            == (rules.task_id, rules.binding, rules.target_count, rules.candidate_limit, materials_digest),
            "T3 manifest task, rule binding, quotas or material digest differ from the supplied inputs")
    readback = verify_handoff(path)
    authorities = {tendency.id: tendency.handoff() for tendency in rules.tendencies}
    by_material = {material.id: material for material in materials}
    runs = unique_index(manifest["runs"], "run_id")
    assessments = unique_index(readback["assessments"], "candidate_id")
    require(readback["binding"] == rules.binding and set(assessments) == {row["candidate_id"] for row in manifest["candidates"]},
            "T3 verify did not read the same binding and candidate IDs")
    candidates, candidate_ids, run_counts, run_changes = [], defaultdict(list), Counter(), Counter()
    for row in manifest["candidates"]:
        candidate_id, tendency_id, material_id = (row[key] for key in ("candidate_id", "tendency_id", "material_id"))
        material = by_material[material_id]
        label, lesion_id = row["lesion"]["source_label"], row["lesion"]["id"]
        lesion = next((item for item in material.lesions if (item.id, item.label) == (lesion_id, label)), None)
        original = row["original"]
        require(lesion is not None and label == row["lesion"]["candidate_label"]
                and original["sha256"] == original["slice"]["sha256"] == material.data.sha256
                and original["provenance"] == material.provenance and original["material_kind"] == material.record["material_kind"]
                and original["t2_reference"] == material.record.get("t2_reference")
                and row["lesion"]["source_finding"] == lesion.findings.get(tendency_id)
                and row["lesion"]["localization_source"] == material.record.get("annotation_source", "supplied_slice_annotation"),
                f"{candidate_id}: candidate refers to a different source slice, lesion or annotation")
        require(expected_source is None or (material_id, lesion_id) == expected_source,
                f"{candidate_id}: candidate differs from the selected reference or lesion")
        run = runs[row["run_id"]]
        method = row["method"]
        require(row["tendency"] == authorities[tendency_id]
                and (run["material_id"], run["lesion_id"], run["tendency_id"]) == (material_id, lesion_id, tendency_id)
                and (run["method"], run["seed"], run["parameters"], run["evaluations"])
                == (method["name"], method["seed"], method["parameters"], method["evaluations"])
                and candidate_id == canonical_digest({"run": run["run_id"], "positions": method["candidate_controls_rc"]}),
                f"{candidate_id}: candidate differs from the bound run or complete tendency")
        item = assessments[candidate_id]
        require(item["matches_generation_record"] is True and item["passes_numeric_rules"] is True
                and item["spatial_checks_pass"] is True and item["tendency_id"] == tendency_id,
                f"{candidate_id}: T3 numeric or spatial readback failed")
        unchanged = item["unchanged_image"]
        require(not unchanged or (item["changed_target_mask_pixels"] == 0 and not item["eligible_for_simulated_selection"]),
                f"{candidate_id}: an unchanged candidate has a different annotation or was eligible for simulated selection")
        candidates.append({
            "candidate_id": candidate_id, "run_id": run["run_id"], "material_id": material_id,
            "lesion_id": lesion_id, "label": label, "source_sha256": original["sha256"],
            "tendency_id": tendency_id, "tendency_version": row["tendency"]["version"],
            "candidate_npz_sha256": row["candidate"]["slice"]["sha256"], "content_sha256": row["candidate"]["content_sha256"],
            "unchanged_image": unchanged, "candidate_diameter_mm": item["candidate_diameter_mm"],
            "eligible_for_simulated_selection": item["eligible_for_simulated_selection"],
        })
        candidate_ids[tendency_id].append(candidate_id)
        run_counts[run["run_id"]] += 1
        run_changes[run["run_id"]] += int(not unchanged)

    changed = sum(run_changes.values())
    require((manifest["candidate_count"], manifest["changed_candidate_count"]) == (len(candidates), changed)
            and all((run["candidate_count"], run["changed_candidate_count"]) == (run_counts[key], run_changes[key])
                    for key, run in runs.items()), "T3 manifest candidate totals differ from the independently read candidates")
    tendencies = unique_index(manifest["tendencies"], "tendency_id")
    require(set(tendencies) == set(authorities), "T3 manifest does not cover every bound tendency")
    skip_reasons = defaultdict(set)
    for skipped in manifest["skipped"]:
        skip_reasons[skipped["tendency_id"]].update(skipped["reasons"])
    for run in runs.values():
        if run.get("reason"):
            skip_reasons[run["tendency_id"]].add(run["reason"])
    for key, row in tendencies.items():
        count = len(candidate_ids[key])
        reasons = sorted(skip_reasons[key])
        zero = (reasons or ["not_requested_or_no_candidate_quota"]) if not count else []
        require(row["candidate_count"] == count and row["reasons"] == reasons and row["zero_result_reasons"] == zero
                and row.get("tendency") == (authorities[key] if not count and reasons else None),
                f"{key}: T3 tendency counts, zero-result reasons or full version differ from readback")
        tendencies[key] = {**row, "tendency": authorities[key], "candidate_ids": candidate_ids[key]}
    return manifest, {
        "t3_purpose": manifest["purpose"], "manifest_sha256": file_digest(path), "binding": rules.binding,
        "target_pair_count": rules.target_count, "candidate_limit": rules.candidate_limit,
        "function_evaluations": sum(run["evaluations"] for run in runs.values()),
        "candidate_count": len(candidates), "changed_candidate_count": changed,
        "unchanged_candidate_count": len(candidates) - changed,
        "independent_numeric_and_spatial_readback_count": len(assessments),
        "tendencies": list(tendencies.values()), "candidates": candidates,
    }


def audit_batch(root, materials_path, rules_path, *, retain_candidates=False, expected_source=None):
    rules = load_example_rules(rules_path)
    materials, digest = load_materials(materials_path)
    status = load_json(root / "status.json")
    require((status["binding"], status["materials_digest"], status["target_count"], status["candidate_limit"])
            == (rules.binding, digest, rules.target_count, rules.candidate_limit), "T3 batch context differs from the supplied inputs")
    batch_id = status["batch_id"]
    with closing(sqlite3.connect((root / "ledger.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        committed = {candidate_id: (round_id, unchanged) for candidate_id, round_id, unchanged in db.execute(
            "SELECT candidate_id, round_id, unchanged FROM candidates WHERE batch_id = ?", (batch_id,))}
        pairs = dict(db.execute("SELECT candidate_id, pair_id FROM selected_pairs WHERE batch_id = ?", (batch_id,)))
    rounds, encountered, counted_pairs, unchanged_candidates = [], set(), set(), []
    generated, selected = Counter(), Counter()
    zero_reasons = defaultdict(set)
    for row in status["rounds"]:
        round_id = row["round_id"]
        manifest_path = (root / row["details"]["manifest"]).resolve()
        require(manifest_path.is_relative_to(root) and file_digest(manifest_path) == row["details"]["manifest_sha256"],
                f"{round_id}: persisted manifest path or digest differs")
        manifest, proof = audit_round(manifest_path, rules, materials, digest, expected_source=expected_source)
        require((manifest["purpose"], manifest["batch_id"], manifest["round_id"], manifest["tendencies"])
                == ("batch_round", batch_id, round_id, row["details"]["tendencies"])
                and (manifest["requested_candidate_count"], manifest["allocated_candidate_count"])
                == (row["requested_count"], row["allocated_count"])
                and proof["candidate_count"] <= row["allocated_count"] <= row["requested_count"],
                f"{round_id}: persisted round allocation or tendency summary differs from the T3 manifest")
        round_pairs = 0
        for candidate in proof["candidates"]:
            candidate_id, tendency_id = candidate["candidate_id"], candidate["tendency_id"]
            require(candidate_id not in encountered and committed.get(candidate_id) == (round_id, int(candidate["unchanged_image"])),
                    f"{candidate_id}: generated or unchanged candidate disagrees with the SQLite ledger")
            encountered.add(candidate_id)
            generated[tendency_id] += 1
            if candidate["unchanged_image"]:
                unchanged_candidates.append(candidate)
            if candidate_id in pairs:
                require(candidate["eligible_for_simulated_selection"] and pairs[candidate_id] == canonical_digest({
                    "content": candidate["content_sha256"], "tendency_version": candidate["tendency_version"],
                }), f"{candidate_id}: simulated selection is not bound to the independently read image and tendency")
                selected[tendency_id] += 1
                round_pairs += 1
                counted_pairs.add(candidate_id)
        require((row["generated_candidate_count"], row["changed_candidate_count"], row["unchanged_candidate_count"], row["selected_count"])
                == (proof["candidate_count"], proof["changed_candidate_count"], proof["unchanged_candidate_count"], round_pairs)
                and (not row["feedback_received"] or row["feedback_simulated"] is True),
                f"{round_id}: round totals or selection purpose differ from readback and the SQLite ledger")
        for tendency in proof["tendencies"]:
            zero_reasons[tendency["tendency_id"]].update(tendency["reasons"] + tendency["zero_result_reasons"])
        round_proof = {**{key: row[key] for key in ("round_id", "requested_count", "allocated_count", "feedback_received")},
                       **{key: proof[key] for key in ("candidate_count", "changed_candidate_count", "unchanged_candidate_count",
                                                     "function_evaluations")},
                       "ledger_selected_pair_count": round_pairs}
        if retain_candidates:
            round_proof.update(proof)
        if "replenishment" in manifest:
            round_proof["replenishment_result"] = manifest["replenishment"].get("result_reason")
        rounds.append(round_proof)
    total, pair_count, unchanged_count = len(encountered), len(counted_pairs), len(unchanged_candidates)
    totals = {
        "generated_candidate_count": total, "unchanged_candidate_count": unchanged_count,
        "changed_candidate_count": total - unchanged_count, "selected_count": pair_count,
        "missing_count": max(0, rules.target_count - pair_count), "remaining_candidate_limit": rules.candidate_limit - total,
    }
    require(encountered == set(committed) and counted_pairs == set(pairs) and totals == {key: status[key] for key in totals},
            "T3 cumulative counts differ from reverse aggregation of candidates and the SQLite ledger")
    tendencies = unique_index(status["tendencies"], "tendency_id")
    require(set(tendencies) == {tendency.id for tendency in rules.tendencies}, "T3 batch does not cover every bound tendency")
    for key, row in tendencies.items():
        reasons = sorted(zero_reasons[key] or {"no_round_generated"}) if not generated[key] else []
        require((row["candidate_count"], row["selected_pair_count"], row["zero_result_reasons"])
                == (generated[key], selected[key], reasons), f"{key}: reverse aggregation differs from the batch tendency summary")
    totals["ledger_selected_pair_count"] = totals.pop("selected_count")
    return {"batch_id": batch_id, "target_pair_count": rules.target_count, "candidate_limit": rules.candidate_limit,
            **totals, "stop_reason": status["stop_reason"], "tendencies": list(tendencies.values()), "rounds": rounds,
            "unchanged_candidates": unchanged_candidates}


def probe_t2(tmp, materials_path, material, lesion, tendency, source):
    image_ref = f"t3-ct://slice/{source['slice_sha256']}"
    annotation_ref = f"msd://Task10_Colon/{source['case_id']}/axial-{source['axial_index_zero_based']}/label-{lesion.label}"
    source_binding, bundle, binding_file = (tmp / name for name in ("t2-input.json", "t2-review.json", "t2-binding.json"))
    write_json(source_binding, {"material_id": material.id, "lesion_id": lesion.id, "cancer_type": "colon",
                               "image_ref": image_ref, "annotation_ref": annotation_ref, "spacing_mm": source["spacing_mm"],
                               "source_sha256": source["slice_sha256"], "interval_mm": list(tendency.interval_mm)})
    invoke("node", "examples/make_t2_localization_review.mjs", bundle, source_binding)
    rule_set, t3_view = load_t2_capability_rules(bundle, purpose="review")
    t4_view = read_t2(bundle, purpose="review", consumer="T4", expected_binding=rule_set.binding)
    require(t3_view["purpose"] == "review" and t3_view["modelValid"] is True and t3_view["generationReady"] is False
            and {**t3_view, "consumer": "T4"} == t4_view, "official T2 readers did not retrieve the same review bundle and rules")
    t2_tendency, = rule_set.tendencies
    reference = rule_set.references[material.id]
    require(t2_tendency.interval_mm == tendency.interval_mm and reference["imageRef"] == image_ref
            and reference["annotationRef"] == annotation_ref and reference["npzSha256"] == material.data.sha256
            and reference["lesionRef"] == lesion.id and reference["pixelSpacingMm"] == source["spacing_mm"]
            and reference["applicableTendencyIds"] == [t2_tendency.id],
            "T2 review rules or reference differ from the selected source, annotation or engineering interval")
    write_json(binding_file, rule_set.binding)
    temp_material = deepcopy(material.record)
    for field in ("slice", "provenance"):
        if isinstance(temp_material[field], str):
            temp_material[field] = str((materials_path.parent / temp_material[field]).resolve())
    temp_material["t2_reference"] = {"image_ref": image_ref, "annotation_ref": annotation_ref, "cancer_type": "colon"}
    observation = lesion.findings[tendency.id]
    for record in temp_material["lesions"]:
        if record["id"] == lesion.id:
            record["findings"][t2_tendency.id] = observation
    probe_materials = tmp / "t2-materials.json"
    write_json(probe_materials, {"schema_version": "t3-materials-1", "materials": [temp_material]})
    probe_path = Path(invoke(sys.executable, "-m", "region_augmentation", "capability", "--t2-handoff", bundle,
                             "--t2-purpose", "review", "--expected-binding", binding_file, "--materials", probe_materials,
                             "--reference-id", material.id, "--lesion-id", lesion.id, "--out", tmp / "probe",
                             *SEARCH, "--top-k", "1"))
    report = load_json(probe_path)
    case, = report["cases"]
    require(report["binding"] == rule_set.binding and report["t2_handoff"]["sha256"] == file_digest(bundle)
            and report["materials"]["manifest_sha256"] == file_digest(probe_materials)
            and report["dispatch_authorized"] is False and report["counts_toward_candidate_limit"] is False
            and report["independent_finding_review_performed"] is False and case["status"] == "numeric_candidate_found"
            and case["reference_id"] == material.id and case["t2_reference"] == reference
            and case["material"]["slice_sha256"] == material.data.sha256 and case["tendency"] == t2_tendency.handoff()
            and case["material"]["provenance"] == material.provenance
            and case["material"]["annotation_source"] == material.record["annotation_source"]
            and case["source_lesion"] == {"id": lesion.id, "label": lesion.label, "observation": observation},
            "T3 capability did not return a trial bound to the same T2 review, source lesion and full tendency")
    trial = case["trial"]
    samples = trial["independent_readback"]
    require(trial["source_diameter_matches_generation"] is True
            and isclose(trial["source_diameter_mm"], source["source_diameter_mm"], rel_tol=0, abs_tol=1e-9)
            and len(samples) == trial["candidate_count"] == trial["changed_candidate_count"] > 0
            and all(row["tendency_id"] == t2_tendency.id and row["matches_generation_record"] is True
                    and row["spatial_checks_pass"] is True and row["passes_numeric_rules"] is True for row in samples),
            "T3 capability candidates or diameter differ from the independent readback")
    tendency_proof = {key: case["tendency"][key] for key in ("id", "version", "original_text", "adopted_text", "t4_review_rule_ids")}
    tendency_proof["source_reference"] = t2_tendency.source["sourceRef"]
    tendency_proof["full_tendency_digest"] = canonical_digest(case["tendency"])
    tendency_proof["rules"] = [{**{key: rule[key] for key in ("id", "kind", "metric", "interval", "targetShare", "comparator", "unit")
                                 if key in rule}, "full_rule_digest": canonical_digest(rule)} for rule in t2_tendency.rules]
    return {
        "purpose": "local_engineering_review_probe", "official_readers": ["T3", "T4"], "binding": rule_set.binding,
        "bundle_sha256": file_digest(bundle), "workbench_bundle_purpose": "review", "generation_ready": False,
        "workbench_model_valid": t3_view["modelValid"], "workbench_capability_status": t3_view["capabilityStatus"],
        "user_confirmed_clinical_task": False, "counts_toward_dispatched_candidate_limit": False,
        "target_pair_count_in_example": rule_set.target_count, "candidate_limit_in_example": rule_set.candidate_limit,
        "reference": reference, "tendency": tendency_proof, "status": case["status"],
        "function_evaluations": trial["evaluations"], "candidate_count": len(samples),
        "samples": [{key: row[key] for key in ("candidate_id", "content_sha256", "candidate_diameter_mm",
                                              "passes_numeric_rules", "spatial_checks_pass", "batch_rule_ids_for_t4")}
                    for row in samples],
    }


def replay_controls(tmp):
    replay = tmp / "replenishment"
    invoke(sys.executable, "-m", "examples.replay_feedback_replenishment", "--out", replay)
    feedback_replay = load_json(replay / "report.json")
    require(feedback_replay["simulated_t4"] is True, "the cohort replay must use explicitly simulated feedback")
    cases = {case: audit_batch(replay / case, replay / "inputs" / materials, replay / "inputs" / rules)
             for case, materials, rules in (
                 ("successful", "materials.json", "open-rules.json"),
                 ("candidate-limit", "materials.json", "limited-rules.json"),
                 ("requested-material-unavailable", "materials.json", "open-rules.json"),
                 ("batch-material-unavailable", "blank-materials.json", "open-rules.json"),
             )}
    identity = tmp / "synthetic"
    invoke(sys.executable, "-m", "examples.replay_engineering_batch", "--inputs", ENGINEERING, "--out", identity)
    synthetic = audit_batch(identity, ENGINEERING / "materials.json", ENGINEERING / "rules.json")
    require(synthetic["unchanged_candidate_count"] > 0, "the synthetic control did not exercise counting the unchanged source")
    return {"annotated_cohort_replenishment": {"simulated_t4": True, "inputs": feedback_replay["inputs"], "cases": cases},
            "synthetic_identity_control": {"simulated_t4": True, **synthetic}}


def retain_batch(staged, manifest_path, destination):
    relative_manifest = manifest_path.relative_to(staged)
    # Reserve the new directory without overwriting any concurrent replay.
    destination.mkdir()
    try:
        staged.replace(destination)
    except OSError:
        with suppress(OSError):
            destination.rmdir()
        raise
    return {"batch_dir": relative_path(destination), "manifest_path": relative_path(destination / relative_manifest),
            "status_path": relative_path(destination / "status.json"), "ledger_path": relative_path(destination / "ledger.sqlite")}


def replay(args):
    materials_path, rules_path = args.materials.resolve(), args.rules.resolve()
    materials, digest = load_materials(materials_path)
    rules = load_example_rules(rules_path)
    material = next((item for item in materials if item.id == args.reference_id), None)
    require(material is not None, f"unknown material reference: {args.reference_id}")
    lesion = next((item for item in material.lesions if item.id == args.lesion_id), None)
    require(lesion is not None, f"unknown lesion in the selected material: {args.lesion_id}")
    tendency = next((item for item in rules.tendencies if item.id == args.tendency_id), None)
    require(tendency is not None, f"unknown engineering tendency: {args.tendency_id}")
    source = trace_source(material, lesion, tendency)
    source["materials_path"] = relative_path(materials_path)
    source["materials_digest"] = digest
    source["engineering_rules_path"] = relative_path(rules_path)
    source["engineering_rules_sha256"] = file_digest(rules_path)
    expected_source = (material.id, lesion.id)
    runtime = {"python": sys.version.split()[0], "numpy": version("numpy"), "scipy": version("scipy"), "pillow": version("Pillow")}
    if args.manifest is not None:
        _, audited = audit_round(args.manifest.resolve(), rules, materials, digest, expected_source=expected_source)
        audited["manifest_path"] = relative_path(args.manifest)
        return {"schema_version": "t5-colon-trace-1", "mode": "manifest_audit",
                "execution_scope": ["annotated_source_provenance", "t3_manifest_readback"], "source": source,
                "engineering_candidate_generation": audited, "runtime": runtime}

    temp_parent = args.batch_out.parent if args.batch_out is not None else None
    if temp_parent is not None:
        temp_parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="corpusforge-t5-colon-", dir=temp_parent) as folder:
        tmp = Path(folder).resolve()
        output = tmp / "initial"
        manifest_path = Path(invoke(
            sys.executable, "-m", "region_augmentation", "batch", "--materials", materials_path, "--example-rules", rules_path,
            "--reference-id", material.id, "--lesion-id", lesion.id, "--tendency-id", tendency.id,
            "--out", output, "--batch-id", "t5-colon-engineering", "--round-id", "initial", "--count", "3", *SEARCH,
        ))
        initial = audit_batch(output, materials_path, rules_path, retain_candidates=True, expected_source=expected_source)
        t2_review = probe_t2(tmp, materials_path, material, lesion, tendency, source)
        controls = replay_controls(tmp)
        node_version = invoke("node", "--version")
        if args.batch_out is not None:
            require(file_digest(manifest_path) == initial["rounds"][0]["manifest_sha256"],
                    "the returned T3 manifest differs from the audited initial round")
            initial["retained_batch"] = retain_batch(output, manifest_path, args.batch_out)
    return {
        "schema_version": "t5-colon-trace-1", "mode": "engineering_replay",
        "execution_scope": ["annotated_source_provenance", "t2_review_and_t3_capability_probe", "t3_engineering_initial_batch",
                            "t3_annotated_replenishment_and_synthetic_controls"],
        "source": source, "t2_review_probe": t2_review,
        "engineering_candidate_generation": initial, "engineering_controls": controls,
        "formal_pipeline": {
            "t2_dispatch": "pending_confirmed_business_task_and_generation_ready_handoff",
            "t4_independent_review": "pending_t4_delivery_and_version_bound_selection_receipt",
            "real_t4_receipts_observed": 0, "independently_accepted_pair_count": None,
            "downstream_task": "pending_user_decision", "end_to_end_throughput": None,
        },
        "runtime": {**runtime, "node": node_version, "search_numeric_threads": 1},
    }


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--materials", type=Path, default=COLON / "materials.json", help="T3 annotated MSD materials manifest")
    parser.add_argument("--rules", type=Path, default=COLON / "rules.json", help="T3 rules for the archived engineering interval")
    parser.add_argument("--reference-id", default="colon_219-axial-42")
    parser.add_argument("--lesion-id", default="colon_219-lesion-1")
    parser.add_argument("--tendency-id", default="example-size")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--manifest", type=Path, help="verify an existing T3 engineering manifest against the input paths")
    mode.add_argument("--batch-out", type=Path, help="retain the generated first-round T3 batch in a new directory")
    parser.add_argument("--out", type=Path, help="write JSON evidence to this file (default: stdout)")
    args = parser.parse_args(argv)
    try:
        upstream = (T3, REPO / "ConstraintModelingAgent/code")
        destination = args.out.resolve() if args.out is not None else None
        if destination is not None:
            inputs = [path.resolve() for path in (args.materials, args.rules, args.manifest) if path is not None]
            require(not any(destination.is_relative_to(root) for root in upstream) and destination not in inputs,
                    "evidence output must be separate from upstream and input files")
        if args.batch_out is not None:
            require(not args.batch_out.is_symlink(), "--batch-out must be a new directory")
            batch_out = args.batch_out.resolve()
            require(not batch_out.exists(), "--batch-out must be a new directory")
            require(not any(batch_out.is_relative_to(root) for root in upstream), "--batch-out must be outside upstream code")
            if destination is not None:
                require(not batch_out.is_relative_to(destination), "evidence output would conflict with --batch-out")
                if destination.is_relative_to(batch_out):
                    reserved = {"rounds", "status.json", "ledger.sqlite", "batch-context.json"}
                    require(destination.relative_to(batch_out).parts[0] not in reserved, "evidence output would replace a T3 batch artifact")
            args.batch_out = batch_out
        evidence = replay(args)
        if args.out:
            write_json(args.out, evidence)
        else:
            print(json.dumps(evidence, ensure_ascii=False, indent=2, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.DatabaseError) as error:
        parser.exit(2, f"T5 colon trace: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
