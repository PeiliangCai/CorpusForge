"""Reproduce the A03, A04 and A05 engineering checks from the repository's T2 and T3 inputs."""

from argparse import ArgumentParser
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from shutil import copyfile, copytree
import subprocess
import sys

from dataset_curation import _T3_CODE
from region_augmentation.io import file_digest, load_json, write_json

from examples.fixed_count import run_fixed_count
from examples.fixtures import (
    OLD_MEASURE, OUTSIDE_FRAGMENT, REUSED_FRAGMENT, SCOPED_FRAGMENT, make_blurred_boundary,
    make_caption_inputs, make_caption_observations, make_ellipse_observations, make_wrong_lesion,
)


_CODE = Path(__file__).resolve().parents[1]
_T3 = Path(_T3_CODE)
_T3_EVIDENCE = _T3 / "evidence"
_T3_INPUTS = _T3_EVIDENCE / "engineering-2026-11-24/inputs"
_BATCH_KEYS = ("generated_candidate_count", "unchanged_candidate_count", "selected_count", "missing_count",
               "remaining_candidate_limit", "stop_reason")


def _cli(project, module, *arguments):
    result = subprocess.run([sys.executable, "-m", module, *map(str, arguments)], cwd=project,
                            capture_output=True, text=True, check=False)
    if result.returncode or not result.stdout.strip():
        raise RuntimeError(f"{module} {arguments[0]} exited {result.returncode}: {result.stderr.strip()}")
    return Path(result.stdout.strip().splitlines()[-1])


def _t3(*arguments):
    return _cli(_T3, "region_augmentation", *arguments)


def _t4(*arguments):
    return _cli(_CODE, "dataset_curation", *arguments)


def _screen(manifest, path, *extra):
    _t4("screen", "--manifest", manifest, "--out", path, *extra)
    return load_json(path)


def _round_manifest(status_path, round_id):
    matches = [row for row in load_json(status_path)["rounds"] if row["round_id"] == round_id]
    if len(matches) != 1:
        raise RuntimeError(f"T3 status does not identify the requested round {round_id}")
    return status_path.parent / matches[0]["details"]["manifest"]


def _screening_rows(report):
    evidence = []
    for row in report["reviews"]:
        facts = row["facts"]
        evidence.append({
            "candidate_id": row["candidate_id"], "status": row["status"], "reasons": row["reasons"],
            **{key: facts.get(key) for key in ("source_label", "candidate_label", "source_diameter_mm", "candidate_diameter_mm",
                                               "same_lesion", "outside_allowed_image_pixels", "protected_image_pixels",
                                               "other_lesion_count", "other_lesion_changed_image_pixels",
                                               "other_lesion_label_mismatch_pixels")},
        })
    return evidence


def _screen_archive(output):
    first = _T3_EVIDENCE / "msd-colon-219/comparison/manifest.json"
    cohort = _T3_EVIDENCE / "msd-colon-cohort"
    catalog = load_json(cohort / "summary.json")
    primary = catalog["primary_case_keys"]
    neighbor = catalog["protection_challenge"]["results_case_key"]
    manifests = {"colon_219": first}
    manifests.update({key: cohort / catalog["cases"][key]["manifest"] for key in (*primary, neighbor)})
    results = {}
    for key, manifest in manifests.items():
        report = _screen(manifest, output / f"{key}.json")
        rows = _screening_rows(report)
        count = 6 if key == "colon_219" else catalog["cases"][key]["totals"]["returned_candidates"]
        if len(rows) != count or any(row["status"] != "passed" for row in rows):
            raise RuntimeError(f"archived T4 screening disagrees with the {key} same-lesion numeric controls: {rows}")
        results[key] = {"manifest": manifest.relative_to(_T3).as_posix(), "manifest_sha256": file_digest(manifest),
                        "candidate_count": len(rows), "status_counts": dict(Counter(row["status"] for row in rows)),
                        "reviews": rows}
    if any(row["other_lesion_count"] <= 0 or row["other_lesion_changed_image_pixels"]
           or row["other_lesion_label_mismatch_pixels"] for row in results[neighbor]["reviews"]):
        raise RuntimeError("the multi-lesion archive did not reproduce preservation of the other lesion")
    no_position = _round_manifest(cohort / "applicability/location-unverified/status.json", "initial")
    report = _screen(no_position, output / "location-unverified.json")
    if report["reviews"]:
        raise RuntimeError("the inapplicable reference unexpectedly has candidate records")
    results["location-unverified"] = {"candidate_count": len(report["reviews"]),
        "material_skips": [{"material_id": row["material_id"], "reasons": row["reasons"]}
                           for row in report["skipped"]]}
    return results, first


def _read_t2(output):
    sources = {
        "preflight": _T3_EVIDENCE / "functional-stage/findings/inputs/t2-preflight.json",
        "review": _T3_EVIDENCE / "functional-stage/capability/review/inputs/t2-review.json",
    }
    results = {}
    for purpose, bundle in sources.items():
        path = output / f"{purpose}.json"
        _t4("read-t2", "--t2-handoff", bundle, "--purpose", purpose, "--out", path)
        view = load_json(path)
        if view["consumer"] != "T4" or view["purpose"] != purpose or view["generationReady"]:
            raise RuntimeError(f"the official T2 reader returned an unexpected {purpose} view")
        results[purpose] = {key: view[key] for key in ("consumer", "purpose", "binding", "engineeringOnly",
                                                      "generationReady", "modelValid", "capabilityStatus")}
        results[purpose]["rule_count"] = len(view["rules"])
    return results


def _qualitative(output):
    archive = _round_manifest(_T3_EVIDENCE / "functional-stage/findings/compound/status.json", "initial")
    pending = _screen(archive, output / "needs-review.json")
    blurred, observation, contrast = make_blurred_boundary(archive, output / "blurred")
    rejected = _screen(blurred, output / "boundary-failed.json", "--observations", observation)
    wrong = _screen(make_wrong_lesion(archive, output / "wrong-lesion"), output / "wrong-lesion.json")
    inputs = output / "omitted-rule-inputs"
    make_caption_inputs(_T3_INPUTS, inputs)
    rules_path = inputs / "rules.json"
    rules = load_json(rules_path)
    rules["task_id"] = "t4-a03-engineering-omission"
    rules["tendencies"][0]["original_text"] += "同一病灶边界清楚。"
    write_json(rules_path, rules)
    omission = _t3("single", "--materials", inputs / "materials.json", "--example-rules", rules_path,
                   "--reference-id", "engine-01", "--tendency-id", "example-widen", "--method", "mhoa", "--budget", 10,
                   "--top-k", 1, "--out", output / "omitted-rule-generation")
    omitted = _screen(omission, output / "rule-omitted.json")
    checks = {"qualitative_evidence_missing": pending, "blurred_boundary": rejected,
              "wrong_lesion": wrong, "omitted_tendency_concept": omitted}
    evidence = {name: _screening_rows(report)[0] for name, report in checks.items()}
    for name, report in checks.items():
        evidence[name]["numeric_rules"] = [row for row in report["reviews"][0]["facts"]["rule_checks"]
                                           if row.get("kind") == "measurement_range"]
    statuses = {name: row["status"] for name, row in evidence.items()}
    if statuses != {"qualitative_evidence_missing": "pending_review", "blurred_boundary": "excluded",
                    "wrong_lesion": "excluded", "omitted_tendency_concept": "rule_gap"}:
        raise RuntimeError(f"qualitative engineering controls returned incorrect decisions: {statuses}, {evidence}")
    for name in ("qualitative_evidence_missing", "blurred_boundary"):
        if (not evidence[name]["numeric_rules"]
                or any(row["status"] != "pass" for row in evidence[name]["numeric_rules"])):
            raise RuntimeError(f"{name} no longer has a numerically valid diameter")
    if not omitted["rule_feedback"]:
        raise RuntimeError("the omitted clear-margin concept was not returned as T2 rule feedback")
    return {"cases": evidence, "edge_contrast": contrast, "t2_feedback": omitted["rule_feedback"]}


def _official_recheck(output):
    script = ("from pathlib import Path; import sys; "
              "sys.path.insert(0, str(Path('tests').resolve())); "
              "from test_screening_feedback import run_feedback_roundtrip; "
              "run_feedback_roundtrip(sys.argv[1])")
    process = subprocess.run([sys.executable, "-c", script, str(output)], cwd=_CODE, capture_output=True, text=True, check=False)
    if process.returncode:
        raise RuntimeError(f"the T2 rule repair exercise exited {process.returncode}: {process.stderr.strip()}")
    status = output / "t3-batch/status.json"
    manifest = _round_manifest(status, "initial")
    published = output / "published"
    common = ("--manifest", manifest, "--t3-status", status, "--out", published)
    initial = _t4("curate", *common, "--observations", output / "initial-observations.json")
    revised = _t4("curate", *common, "--revised-rule-source", output / "resolved-t2.json",
                  "--previous-report", output / "initial-screening.json", "--observations", output / "recheck-observations.json")
    initial_read = _checked_readback(initial, output / "initial-readback.json")
    revised_read = _checked_readback(revised, output / "revised-readback.json")
    review, = revised_read["reviews"]["rounds"][0]["reviews"]
    original_check, = review["history"]
    intake = load_json(output / "t2-hold.json")
    reply = load_json(output / "t2-recorded-result.json")
    initial_b, revised_b = review["generation_binding"], review["review_binding"]
    if (initial == revised or initial_read["pairs"] or len(revised_read["pairs"]) != 1
            or initial_b != initial_read["manifest"]["binding"] or revised_b == initial_b
            or original_check["status"] != "rule_gap" or review["status"] != "passed"
            or (initial.parent / "feedback.json").exists() or (revised.parent / "feedback.json").exists()
            or intake["intake_status"] != "hold_requested" or reply["outcome"] != "rules_aligned"):
        raise RuntimeError("the confirmed T2 repair did not produce an audited T4 recheck of the same candidate")
    return {"fixture": "initial_t2_workbench_model_omission", "candidate_id": review["candidate_id"],
            "original_status": original_check["status"], "revised_status": review["status"],
            "initial_generation_binding": initial_b, "revised_review_binding": revised_b,
            "t2_hold_status": intake["intake_status"], "t2_recorded_outcome": reply["outcome"],
            "revised_delivery_pairs": len(revised_read["pairs"]), "original_history_retained": True}


def _checked_readback(archive, report_path):
    _t4("read-delivery", "--bundle", archive, "--out", report_path)
    report = load_json(report_path)
    summary = report["summary"]
    indexed = {pair["pair_id"] for pair in report["pairs"]}
    reviews = [row for round_record in report["reviews"]["rounds"] for row in round_record["reviews"]]
    selected = {row["pair_id"] for row in reviews if row["selected"]}
    tendency_counts = Counter(row["tendency_id"] for row in reviews)
    selected_by_tendency = Counter(row["tendency_id"] for row in reviews if row["selected"])
    remaining = summary["candidate_limit"] - len(reviews) if summary["batch_id"] is not None else None
    if (indexed != selected or len(indexed) != summary["selected_count"]
            or len(reviews) != summary["generated_candidate_count"]
            or summary["missing_count"] != summary["target_count"] - len(indexed)
            or summary["remaining_candidate_limit"] != remaining
            or any(row["candidate_count"] != tendency_counts[row["tendency_id"]]
                   or row["selected_count"] != selected_by_tendency[row["tendency_id"]] for row in summary["tendencies"])):
        raise RuntimeError("the archived reviews and pair index do not reproduce the delivery statistics")
    return report


def _public_delivery(manifest, output):
    archive = _t4("curate", "--manifest", manifest, "--caption-format", "measurement", "--out", output / "published")
    moved = output / "colon-219-measurement.zip"
    archive.rename(moved)
    copied = output / "copied-folder"
    copytree(archive.parent / "deliverable", copied)
    readback = _checked_readback(moved, output / "zip-readback.json")
    if readback != _checked_readback(copied, output / "folder-readback.json"):
        raise RuntimeError("the copied delivery folder and moved ZIP produce different content")
    pair, = readback["pairs"]
    caption = pair["caption"]
    if caption["format"] != "measurement" or caption["method"] != "verified_measurement" or not caption["measurements"]:
        raise RuntimeError("the original-free public sample did not use verified, unit-bearing measurements")
    return {"sample": moved.name, "archive_sha256": file_digest(moved), "pair_id": pair["pair_id"],
            "candidate_id": pair["candidate_id"], "caption": caption, "copied_directory_equals_moved_zip": True}


def _round_status(path):
    status = load_json(path)
    return {key: status[key] for key in _BATCH_KEYS}


def _supplement(common, status_path, feedback_path, directive):
    _t3("replenish", *common, "--input", feedback_path, "--methods", "mscea", "hybrid", "--seeds", 23, 37)
    return _round_manifest(status_path, directive["round_id"])


def _batch(output):
    inputs = output / "inputs"
    make_caption_inputs(_T3_INPUTS, inputs)
    rules = inputs / "rules.json"
    materials = inputs / "materials.json"
    batch = output / "t3"
    state = output / "t4.sqlite"
    status_path = batch / "status.json"
    shared_t3 = ("--materials", materials, "--example-rules", rules, "--out", batch, "--budget", 60, "--population", 10)
    initial = _t3("batch", *shared_t3, "--batch-id", "t4-a05-engineering", "--round-id", "initial", "--count", 4,
                  "--method", "hybrid", "--seed", 11)
    first_screened = _screen(initial, output / "initial-screen.json", "--t3-status", status_path)
    first_obs = make_caption_observations(initial, first_screened, output / "initial-observations.json")
    first = output / "initial"
    _t4("curate", "--manifest", initial, "--t3-status", status_path, "--state", state, "--out", first,
        "--caption-format", "short", "--observations", first_obs, "--next-round-id", "supplement")
    feedback_path = first / "feedback.json"
    first_feedback = load_json(feedback_path)
    directive = first_feedback["replenishment"]
    if (len(first_feedback["selected"]) != 3 or directive["missing_count"] != 1
            or first_feedback["source"]["producer"] != "T4" or first_feedback["simulated_t4"] is not True):
        raise RuntimeError("the first round did not retain three changed pairs and request one missing pair")
    supplement = _supplement(shared_t3, status_path, feedback_path, directive)
    final_screened = _screen(supplement, output / "supplement-screen.json", "--t3-status", status_path)
    final_obs = make_caption_observations(supplement, final_screened, output / "supplement-observations.json")
    curate_args = ("curate", "--manifest", supplement, "--t3-status", status_path, "--state", state, "--out", first,
                   "--caption-format", "short", "--observations", final_obs)
    final_archive = _t4(*curate_args)
    if final_archive == first / "delivery.zip" or not final_archive.is_file():
        raise RuntimeError("the shared output directory did not return the second publication's ZIP")
    second = final_archive.parent
    second_feedback = load_json(second / "feedback.json")
    _t3("feedback", "--out", batch, "--round-id", "supplement", "--input", second / "feedback.json")
    final_status = _round_status(status_path)
    if final_status != {"generated_candidate_count": 5, "unchanged_candidate_count": 1, "selected_count": 4,
                         "missing_count": 0, "remaining_candidate_limit": 2, "stop_reason": "target_reached"}:
        raise RuntimeError(f"unexpected final T3 curation totals: {final_status}")
    original_digest = file_digest(final_archive)
    if _t4(*curate_args) != final_archive or file_digest(final_archive) != original_digest:
        raise RuntimeError("replaying the second T4 round changed the delivery")
    tendencies = [{key: row[key] for key in ("tendency_id", "candidate_count", "selected_pair_count", "zero_result_reasons")}
                  for row in load_json(status_path)["tendencies"]]
    if not any(row["candidate_count"] == 0 and row["zero_result_reasons"] for row in tendencies):
        raise RuntimeError("the unavailable tendency disappeared from the batch summary")
    moved = output / "synthetic-short.zip"
    final_archive.rename(moved)
    batch.rename(output / "t3-detached")
    readback = _checked_readback(moved, output / "detached-readback.json")
    captions = [row["caption"] for row in readback["pairs"]]
    if len(captions) != final_status["selected_count"] or any(row["format"] != "short" for row in captions):
        raise RuntimeError("the moved short-text package does not reproduce T3's selected total or T4's format")
    reused = [row for row in captions if row["method"] == "reused_original"]
    if not reused or any(row["text"] != REUSED_FRAGMENT for row in reused):
        raise RuntimeError("the sample did not retain the original verified and still accurate text")
    updated = [row for row in captions if row["method"] == "cropped_and_updated_original"]
    if not updated or any(SCOPED_FRAGMENT not in row["text"] or OUTSIDE_FRAGMENT in row["text"] or OLD_MEASURE in row["text"]
                          for row in updated):
        raise RuntimeError("the sample did not retain in-scope original text and update the measured fact")
    return {"source": first_feedback["source"], "first_round_selected": len(first_feedback["selected"]),
            "replenishment": directive, "supplement_selected": len(second_feedback["selected"]), "final": final_status,
            "tendencies": tendencies, "sample": moved.name, "archive_sha256": file_digest(moved),
            "copied_with_t3_directory_detached": True, "replay_preserved_archive": True,
            "captions": captions}


def _material_unavailable(output):
    inputs = output / "inputs"
    make_caption_inputs(_T3_INPUTS, inputs)
    materials = inputs / "materials.json"
    batch = output / "t3"
    status = batch / "status.json"
    document = load_json(materials)
    document["materials"] = [row for row in document["materials"] if row["id"] == "engine-03"]
    write_json(materials, document)
    manifest = _t3("batch", "--materials", materials, "--example-rules", inputs / "rules.json", "--out", batch,
                   "--batch-id", "t4-a05-unavailable", "--round-id", "initial", "--count", 2)
    published = output / "published"
    archive = _t4("curate", "--manifest", manifest, "--t3-status", status, "--out", published)
    feedback = load_json(published / "feedback.json")
    readback = _checked_readback(archive, output / "readback.json")
    if not (readback["summary"]["stop_reason"] == "material_unavailable" and not readback["pairs"]
            and "replenishment" not in feedback):
        raise RuntimeError("the batch with no target annotations did not stop with zero pairs")
    return {"stop_reason": readback["summary"]["stop_reason"], "selected": len(readback["pairs"]),
            "t3_status": _round_status(status)}


def _confirmed_distribution(output):
    inputs = _T3_EVIDENCE / "functional-stage/findings/inputs"
    batch, state = output / "t3", output / "t4.sqlite"
    status = batch / "status.json"
    common = ("--materials", inputs / "materials.json", "--t2-handoff", inputs / "t2-preflight.json",
              "--t2-purpose", "preflight", "--out", batch, "--budget", 60)
    manifest_path = _t3("batch", *common, "--batch-id", "t4-a05-confirmed-share", "--round-id", "initial",
                        "--reference-id", "compound", "--count", 1, "--method", "mscea", "--seed", 11)
    first = load_json(manifest_path)
    candidate, = first["candidates"]
    tendency_id = candidate["tendency_id"]
    group_steps = []
    # There is no independent qualitative review for this task. Spend the recorded quota on the same rules.
    for _ in range(first["cumulative_batch_candidate_limit"]):
        manifest = load_json(manifest_path)
        round_id = manifest["round_id"]
        archive = _t4("curate", "--manifest", manifest_path, "--t3-status", status, "--state", state,
                      "--out", output / round_id)
        feedback_path = archive.parent / "feedback.json"
        feedback = load_json(feedback_path)
        if feedback["selected"]:
            raise RuntimeError("the distribution engineering task selected a pair without independent qualitative evidence")
        directive = feedback.get("replenishment")
        if not directive:
            _t3("feedback", "--out", batch, "--round-id", round_id, "--input", feedback_path)
            break
        group, = directive["groups"]
        if (group["tendency_id"] != tendency_id or group["missing_count"] != 2
                or group["tendency_version"] != candidate["tendency"]["version"]):
            raise RuntimeError("T4 did not request the minimum confirmed share with the bound tendency version")
        manifest_path = _supplement(common, status, feedback_path, directive)
        supplement = load_json(manifest_path)["replenishment"]
        group_result, = supplement["groups"]
        if not group_result["generated_candidate_count"] or group_result["tendency_id"] != tendency_id:
            raise RuntimeError("T3 did not consume the T4 request for the confirmed distribution group")
        group_steps.append({"request": directive, "generated_for_group": group_result["generated_candidate_count"],
                            "generated_in_round": supplement["generated_candidate_count"]})
    final = _round_status(status)
    summary = _checked_readback(archive, output / "readback.json")["summary"]
    distribution, = summary["distribution"]
    if (not group_steps or final["stop_reason"] != "candidate_limit_reached" or summary["selected_count"]
            or distribution["denominator"] or distribution["minimum_matching_at_target"] != 2):
        raise RuntimeError(f"the distribution task ended without the expected recorded quota and shortfall: {final}")
    return {"rounds_requested": group_steps, "final": final, "distribution": distribution}


def _measured_distribution(output):
    output.mkdir(parents=True, exist_ok=True)
    source = load_json(_T3_INPUTS / "materials.json")["materials"][0]
    slice_path = output / source["slice"]
    copyfile(_T3_INPUTS / source["slice"], slice_path)
    bundle = output / "t2-preflight.json"
    completed = subprocess.run(["node", str(_CODE / "examples/make_t2_share.mjs"), str(bundle), str(slice_path)],
                               capture_output=True, text=True, check=False)
    if completed.returncode:
        raise RuntimeError(f"T2 could not confirm the synthetic distribution task: {completed.stderr.strip()}")
    source_ref, = load_json(bundle)["snapshot"]["confirmed_values"]["references"]
    tendency_id, = source_ref["applicableTendencyIds"]
    source.update(id=source_ref["id"], original_description=None,
                  t2_reference={"image_ref": source_ref["imageRef"], "annotation_ref": source_ref["annotationRef"],
                                "cancer_type": source_ref["cancerType"]})
    source["lesions"][0].update(id=source_ref["lesionRef"], findings={
        tendency_id: {"status": "present", "basis": "由合成模板构造的椭圆标签与已知边缘强度设置。"},
    })
    source["lesions"][1]["findings"] = {}
    materials = output / "materials.json"
    write_json(materials, {"schema_version": "t3-materials-1", "materials": [source]})
    batch = output / "t3"
    manifest = _t3("batch", "--materials", materials, "--t2-handoff", bundle, "--t2-purpose", "preflight", "--out", batch,
                   "--batch-id", "t4-a05-verified-share", "--round-id", "initial", "--count", 2, "--method", "mscea",
                   "--budget", 60, "--seed", 11, "--top-k", 2, "--max-displacement-px", 1)
    observations, measured = make_ellipse_observations(manifest, output / "observations.json")
    archive = _t4("curate", "--manifest", manifest, "--t3-status", batch / "status.json", "--observations", observations,
                  "--out", output / "published")
    _t3("feedback", "--out", batch, "--round-id", "initial", "--input", archive.parent / "feedback.json")
    readback = _checked_readback(archive, output / "readback.json")
    distribution, = readback["summary"]["distribution"]
    if ([distribution[key] for key in ("numerator", "denominator", "status")] != [2, 2, "met"]
            or load_json(batch / "status.json")["selected_count"] != 2):
        raise RuntimeError(f"the confirmed engineering share differs from the independently verified pair set: {distribution}")
    return {"distribution": distribution, "same_lesion_fixture_measurements": measured,
            "verified_pair_ids": [pair["pair_id"] for pair in readback["pairs"]], "t3_status": _round_status(batch / "status.json")}


def run(output):
    output = output.resolve()
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError("choose a new or empty acceptance output directory")
    output.mkdir(parents=True, exist_ok=True)
    archive, first = _screen_archive(output / "screened-archives")
    report = {"schema_version": "t4-engineering-acceptance-1", "engineering_only": True, "archived_screens": archive,
              "runtime": {"python": sys.version.split()[0],
                          **{name: version(name) for name in ("numpy", "scipy", "Pillow")},
                          "node": subprocess.check_output(["node", "--version"], text=True).strip()},
              "official_t2": _read_t2(output / "official-t2"), "qualitative": _qualitative(output / "qualitative"),
              "rule_revision": _official_recheck(output / "rule-revision"),
              "public_delivery": _public_delivery(first, output / "public-delivery"),
              "batch": _batch(output / "batch"), "confirmed_distribution": _confirmed_distribution(output / "distribution"),
              "measured_distribution": _measured_distribution(output / "measured-distribution"),
              "unavailable": _material_unavailable(output / "unavailable"),
              "a05_fixed_count": run_fixed_count(output / "a05-fixed-count", t3=_t3, t4=_t4)}
    path = output / "report.json"
    write_json(path, report)
    return path


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    print(run(parser.parse_args().out))
