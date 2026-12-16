"""Run the T3 CLI against annotated MSD CT with explicitly simulated T4 requests."""

from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from shutil import copyfile
import sqlite3
import subprocess
import sys

from region_augmentation.io import file_digest, load_json, write_json
from region_augmentation.rules import load_example_rules


_CODE = Path(__file__).resolve().parents[1]
_COHORT = _CODE / "evidence/msd-colon-cohort"


def _cli(*args):
    command = [sys.executable, "-m", "region_augmentation", *map(str, args)]
    subprocess.run(command, cwd=_CODE, check=True, capture_output=False)


def _inputs(output):
    output.mkdir(parents=True)
    data = load_json(_COHORT / "applicability/materials.json")
    first, blank = data["materials"]
    second = load_json(_COHORT / "cases/colon_215/input/materials.json")["materials"][0]
    for row, origin in ((first, _COHORT / "applicability"), (second, _COHORT / "cases/colon_215/input"),
                        (blank, _COHORT / "applicability")):
        for key in ("slice", "provenance"):
            name = f"{row['id']}-{Path(row[key]).name}"
            copyfile(origin / row[key], output / name)
            row[key] = name
    second_findings = second["lesions"][0]["findings"]
    second_findings["example-secondary-size"] = second_findings.pop("example-size")
    data["materials"] = [first, second, blank]
    write_json(output / "materials.json", data)
    write_json(output / "blank-materials.json", {**data, "materials": [blank]})
    primary = load_json(_COHORT / "cases/colon_207/input/rules.json")["tendencies"][0]
    secondary = {**load_json(_COHORT / "cases/colon_215/input/rules.json")["tendencies"][0],
                 "id": "example-secondary-size"}
    unavailable = {**primary, "id": "example-no-labeled-source"}
    for name, limit in (("open", 10), ("limited", 3)):
        write_json(output / f"{name}-rules.json", {"schema_version": "t3-example-rules-1",
                   "task_id": f"t3-feedback-replenishment-{name}", "target_count": 4, "candidate_limit": limit,
                   "tendencies": [primary, secondary, unavailable]})
    return {"primary_reference": first["id"], "secondary_reference": second["id"], "blank_reference": blank["id"],
            "archived_input_materials": ["cases/colon_207/input", "cases/colon_215/input", "control/input"]}


def _snapshot(output):
    status = load_json(output / "status.json")
    fields = ("generated_candidate_count", "changed_candidate_count", "unchanged_candidate_count", "selected_count",
              "missing_count", "remaining_candidate_limit", "stop_reason", "final")
    with closing(sqlite3.connect(output / "ledger.sqlite")) as db:
        counts = {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                  for table in ("rounds", "candidates", "selected_pairs")}
    if counts != {"rounds": len(status["rounds"]), "candidates": status["generated_candidate_count"],
                  "selected_pairs": status["selected_count"]}:
        raise RuntimeError("the exported status differs from the persisted counts")
    return {**{field: status[field] for field in fields}, "sqlite_rows": counts,
            "status_sha256": file_digest(output / "status.json"),
            "tendencies": [{key: row[key] for key in ("tendency_id", "candidate_count", "selected_pair_count",
                                                     "zero_result_reasons")} for row in status["tendencies"]], "rounds": [
        {"round_id": row["round_id"], "round_number": row["round_number"], "requested_count": row["requested_count"],
         "allocated_count": row["allocated_count"], "candidate_count": row["generated_candidate_count"],
         "selected_count": row["selected_count"], "feedback_received": row["feedback_received"],
         "manifest_sha256": row["details"]["manifest_sha256"]} for row in status["rounds"]]}


def _unchanged_on_replay(snapshot):
    return {key: snapshot[key] for key in ("sqlite_rows", "status_sha256")}


def _readback(output, round_id, select_count=None):
    status = load_json(output / "status.json")
    row = next(row for row in status["rounds"] if row["round_id"] == round_id)
    manifest_path = output / row["details"]["manifest"]
    report_path = output / f"{round_id}-readback.json"
    feedback_path = output / f"{round_id}-t4-simulated.json"
    _cli("verify", "--manifest", manifest_path, "--out", report_path, "--feedback-out", feedback_path)
    manifest = load_json(manifest_path)
    readback = load_json(report_path)
    feedback = load_json(feedback_path)
    feedback["selected"] = feedback["selected"][:select_count]
    feedback["source"] = {"producer": "T4 simulation", "review_record_ref": report_path.name}
    feedback["simulation_note"] = "工程复验按独立数值与空间读回模拟选择。"
    write_json(feedback_path, feedback)
    assessments = {item["candidate_id"]: item for item in readback["assessments"]}
    chosen = {item["candidate_id"]: item["pair_id"] for item in feedback["selected"]}
    evidence = {"manifest": row["details"]["manifest"], "manifest_sha256": file_digest(manifest_path),
                "candidates": [], "function_evaluations": sum(run["evaluations"] for run in manifest["runs"]),
                "runs": [{key: run[key] for key in ("run_id", "method", "seed", "material_id", "tendency_id", "evaluations",
                                                     "candidate_count", "reason", "duplicate_candidates_excluded")
                          if key in run} for run in manifest["runs"]],
                "tendencies": [{key: tendency[key] for key in ("tendency_id", "candidate_count", "zero_result_reasons")}
                               for tendency in manifest["tendencies"]]}
    if "replenishment" in manifest:
        evidence["replenishment"] = manifest["replenishment"]
    for candidate in manifest["candidates"]:
        candidate_id = candidate["candidate_id"]
        item = assessments[candidate_id]
        evidence["candidates"].append({
            "candidate_id": candidate_id, "reference_id": candidate["material_id"], "tendency_id": candidate["tendency_id"],
            "tendency_version": candidate["tendency"]["version"], "original_sha256": candidate["original"]["sha256"],
            "content_sha256": candidate["candidate"]["content_sha256"], "npz_sha256": candidate["candidate"]["slice"]["sha256"],
            "run_id": candidate["run_id"], "source_diameter_mm": item["source_diameter_mm"],
            "candidate_diameter_mm": item["candidate_diameter_mm"], "unchanged": item["unchanged_image"],
            "matches_generation_record": item["matches_generation_record"], "numeric_pass": item["passes_numeric_rules"],
            "spatial_pass": item["spatial_checks_pass"], "simulated_selected_pair_id": chosen.get(candidate_id),
        })
    return feedback_path, evidence


def _attach_request(path, previous, round_id, round_number, missing, requested, groups=()):
    feedback = load_json(path)
    feedback["replenishment"] = {"round_id": round_id, "round_number": round_number, "missing_count": missing,
                                 "requested_candidate_count": requested, "groups": list(groups),
                                 "parent_manifest_sha256": previous["manifest_sha256"]}
    write_json(path, feedback)
    return feedback


def _try_terminal(output, replenish, feedback_path, previous, round_number, missing, terminal_reason):
    prior = _snapshot(output)
    first = _attach_request(feedback_path, previous, "stop", round_number, missing, 3)
    _cli(*replenish, feedback_path)
    settled = _snapshot(output)
    if settled["sqlite_rows"] != prior["sqlite_rows"] or settled["stop_reason"] != terminal_reason:
        raise RuntimeError("a terminal request changed counts or failed to return the terminal reason")
    _cli(*replenish, feedback_path)
    repeat = _snapshot(output)
    second = _attach_request(feedback_path, previous, "alternate-stop", round_number, missing, 3)
    _cli(*replenish, feedback_path)
    alternate = _snapshot(output)
    if settled != repeat or settled != alternate:
        raise RuntimeError("a repeated or alternate stop round changed the terminal state")
    return [first, second], settled, {"terminal_replenish": _unchanged_on_replay(repeat),
                                     "alternate_terminal_replenish": _unchanged_on_replay(alternate)}


def _run_case(output, inputs, sources, name):
    output = output / name
    limit = name == "candidate-limit"
    no_requested_material = name == "requested-material-unavailable"
    no_batch_material = name == "batch-material-unavailable"
    rules_path = inputs / ("limited-rules.json" if limit else "open-rules.json")
    rules = load_example_rules(rules_path)
    versions = {tendency.id: tendency.version for tendency in rules.tendencies}

    def group(tendency, reference, missing, requested):
        return {"tendency_id": tendency, "tendency_version": versions[tendency], "reference_ids": [reference],
                "missing_count": missing, "requested_candidate_count": requested}

    materials_path = inputs / ("blank-materials.json" if no_batch_material else "materials.json")
    common = ("--materials", materials_path, "--example-rules", rules_path, "--out", output,
              "--budget", "60", "--population", "10")
    reference = sources["blank_reference"] if no_batch_material else sources["primary_reference"]
    _cli("batch", *common, "--batch-id", f"t3-feedback-{name}", "--round-id", "initial", "--count", "2",
         "--method", "mscea", "--seed", "11", "--reference-id", reference, "--tendency-id", "example-size")
    first = _snapshot(output)
    initial_path, initial = _readback(output, "initial", 1)
    replenish = ("replenish", *common, "--methods", "mscea", "hybrid", "--seeds", 11, 23, 37, "--input")
    if no_batch_material:
        requests, final, replays = _try_terminal(output, replenish, initial_path, initial, 2, 4, "material_unavailable")
        if final["generated_candidate_count"] or final["selected_count"] or not final["final"]:
            raise RuntimeError("an unmatched batch produced or selected a candidate")
        return {"terminal_requests": requests, "outputs": [initial], "statuses": {"initial_before_feedback": first},
                "replays": replays, "final": final}
    primary_group = group("example-size", sources["primary_reference"], 1, 1)
    secondary_group = group("example-secondary-size", sources["secondary_reference"], 2, 1)
    blank_group = group("example-no-labeled-source", sources["blank_reference"], 2, 4 if no_requested_material else 1)
    groups = [blank_group] if no_requested_material else [secondary_group, blank_group, primary_group]
    request = _attach_request(initial_path, initial, "supplement", 2, 3, 4, groups)
    if limit:
        with ThreadPoolExecutor(max_workers=2) as executor:
            calls = [executor.submit(_cli, *replenish, initial_path) for _ in range(2)]
            for call in calls:
                call.result()
    else:
        _cli(*replenish, initial_path)
    pending = _snapshot(output)
    _cli(*replenish, initial_path)
    replayed = _snapshot(output)
    _cli("feedback", "--out", output, "--round-id", "initial", "--input", initial_path)
    legacy_replay = _snapshot(output)
    if pending != replayed or pending != legacy_replay:
        raise RuntimeError("replaying the round or its parent selection changed rows or manifests")
    supplement_path, supplement = _readback(output, "supplement")
    states = {"initial_before_feedback": first, "first_replenishment": pending}
    replays = {"replenish": _unchanged_on_replay(replayed), "parent_feedback": _unchanged_on_replay(legacy_replay)}
    outputs = [initial, supplement]
    terminal_requests = []
    if no_requested_material:
        expected = (2, 1, 3, 8, None)
        final = pending
        if supplement["replenishment"]["result_reason"] != "requested_material_unavailable" or final["final"]:
            raise RuntimeError("an unmatched priority scope closed a batch with other eligible sources")
    else:
        _cli("feedback", "--out", output, "--round-id", "supplement", "--input", supplement_path)
        reviewed = _snapshot(output)
        _cli("feedback", "--out", output, "--round-id", "supplement", "--input", supplement_path)
        repeated_review = _snapshot(output)
        if reviewed != repeated_review:
            raise RuntimeError("replaying the supplement selection changed rows or manifests")
        states["supplement_after_feedback"] = reviewed
        replays["supplement_feedback"] = _unchanged_on_replay(repeated_review)
        expected = (3, 2, 2, 0, "candidate_limit_reached") if limit else (5, 4, 0, 5, "target_reached")
        terminal_requests, final, terminal_replays = _try_terminal(
            output, replenish, supplement_path, supplement, 3, expected[2], expected[4],
        )
        replays.update(terminal_replays)
    final_counts = tuple(final[key] for key in ("generated_candidate_count", "selected_count", "missing_count",
                                                "remaining_candidate_limit", "stop_reason"))
    if final_counts != expected:
        raise RuntimeError(f"{name} final counts changed: {final_counts}")
    ready_groups = supplement["replenishment"]["groups"]
    if (limit and (ready_groups[0]["generated_candidate_count"] != 1 or any(
            row["generated_candidate_count"] for row in ready_groups[1:]))):
        raise RuntimeError("the highest priority group did not receive the last candidate slot")
    if not limit:
        blank = next(row for row in ready_groups if row["tendency_id"] == "example-no-labeled-source")
        if blank["generated_candidate_count"] or blank["reasons"] != ["source_lesion_missing"]:
            raise RuntimeError("the requested reference with no source annotation was used")
    identities = {(row["original_sha256"], row["tendency_version"], row["content_sha256"])
                  for item in outputs for row in item["candidates"]}
    if len(identities) != final["generated_candidate_count"]:
        raise RuntimeError("a candidate repeated within or across rounds")
    return {"request": request, "terminal_requests": terminal_requests, "outputs": outputs, "statuses": states,
            "replays": replays, "concurrent_replenishment_submissions": 2 if limit else 0, "final": final}


def replay(output):
    output = output.resolve()
    if output.exists() and any(output.iterdir()):
        raise ValueError("choose an empty replay output directory")
    inputs = output / "inputs"
    sources = _inputs(inputs)
    cases = {name: _run_case(output, inputs, sources, name)
             for name in ("successful", "candidate-limit", "requested-material-unavailable", "batch-material-unavailable")}
    report = {"schema_version": "t3-feedback-replenishment-replay-1", "simulated_t4": True, "engineering_only": True,
              "source_data": "MSD Task10_Colon, CC BY-SA 4.0", "inputs": sources, "cases": cases}
    write_json(output / "report.json", report)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    replay(parser.parse_args().out)
