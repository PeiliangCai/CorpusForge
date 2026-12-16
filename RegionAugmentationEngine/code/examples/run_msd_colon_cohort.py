"""Run and independently reproduce the prespecified MSD Colon comparisons."""

from __future__ import annotations

import argparse
from contextlib import redirect_stderr
from importlib.metadata import version
from io import StringIO
import math
import os
from pathlib import Path
import platform
from shlex import join
import sys
from time import perf_counter

from examples.audit_msd_colon import audit
from examples.msd_colon_cohort_results import (
    BUDGET, METHODS, SEEDS, CaseEvidence, aggregate, compare_repetitions, summarize_case,
)
from region_augmentation.__main__ import main as engine_cli
from region_augmentation.io import InputError, file_digest, load_json, write_bytes, write_json


DEFAULT_COHORT = Path("evidence/msd-colon-cohort/cohort.json")
INPUT_FILES = ("materials.json", "rules.json", "source.json", "slice.npz")
SETTINGS = {
    "methods": list(METHODS),
    "seeds": list(SEEDS),
    "evaluations_per_method_seed": BUDGET,
    "top_k_per_method_seed": 1,
    "population_size": 10,
    "n_controls": 8,
    "max_displacement_px_per_axis": 3,
    "margin_px": 6,
    "mscea_hybrid_alpha": 1 / 512,
    "mscea_hybrid_initial_radius_px": 1,
    "interval_from_baseline_increment_mm": [0.5, 2.0],
    "includes_identity_control": True,
}


def _validate(condition, message):
    if not condition:
        raise InputError(message)


def _cohort(cohort_path):
    index = load_json(cohort_path)
    _validate(index.get("schema_version") == "t3-msd-colon-cohort-inputs-1", "unexpected cohort input index schema")
    primary = index["primary_case_keys"]
    _validate(isinstance(primary, list) and primary and len(primary) == len(set(primary)),
              "cohort requires unique primary case keys")
    entries = index["cases"]
    _validate(len({entries[key]["case_id"] for key in primary}) == len(primary), "primary cases must use distinct patient volumes")
    challenge = index["protection_challenge"]
    keys = list(primary)
    if challenge["status"] == "selected":
        key = challenge["case_key"]
        _validate(challenge["reuses_primary_slice"] is (key in primary) and
                  challenge["input_dir"] == entries[key]["input_dir"], "challenge reuse or input directory disagrees with case index")
        _validate(sum(size >= 16 for size in entries[key]["component_sizes_in_label_order"]) >= 2,
                  "challenge requires two annotated components of at least 16 pixels")
        if key not in primary:
            keys.append(key)
    else:
        _validate(challenge["status"] == "unavailable", "unexpected protection challenge status")
    return index, keys


def _validate_input(input_dir, entry):
    _validate(all((input_dir / filename).is_file() for filename in INPUT_FILES), f"{input_dir}: input files are incomplete")
    source = load_json(input_dir / "source.json")
    plan, slice_row = source["prespecified_comparison"], source["slice"]
    _validate(all(plan[key] == value for key, value in SETTINGS.items()),
              f"{input_dir}: source plan differs from the fixed comparison settings")
    baseline = source["baseline_measurement"]["diameter_mm"]
    _validate(plan["closed_interval_mm"] == [baseline + increment for increment in SETTINGS["interval_from_baseline_increment_mm"]],
              f"{input_dir}: numerical interval differs from the planned baseline increments")
    expected = {
        "case_id": source["case_id"],
        "training_entry_zero_based_index": source["training_entry_zero_based_index"],
        "axial_index_zero_based": slice_row["axial_index_zero_based"],
        "baseline_diameter_mm": baseline,
        "closed_interval_mm": plan["closed_interval_mm"],
        "annotated_pixels": slice_row["annotated_pixels"],
        "annotated_area_mm2": slice_row["annotated_area_mm2"],
        "component_sizes_in_label_order": slice_row["component_sizes_in_label_order"],
    }
    _validate(all(entry[key] == value for key, value in expected.items()),
              f"{input_dir}: case entry disagrees with source provenance")
    material, = load_json(input_dir / "materials.json")["materials"]
    tendency, = load_json(input_dir / "rules.json")["tendencies"]
    target, = (lesion for lesion in material["lesions"] if lesion["label"] == slice_row["target_label"])
    _validate(material["slice"] == "slice.npz" and material["provenance"] == "source.json" and
              tendency["interval_mm"] == plan["closed_interval_mm"] and file_digest(input_dir / "slice.npz") == slice_row["sha256"],
              f"{input_dir}: declared slice, provenance, interval or slice SHA-256 disagrees")
    return material["id"], target["id"], tendency["id"]


def _stage_inputs(source, destination):
    if source.resolve() == destination.resolve():
        return
    for filename in INPUT_FILES:
        original, copy = source / filename, destination / filename
        if copy.exists():
            _validate(file_digest(copy) == file_digest(original), f"input copy differs from the cohort source: {copy}")
        else:
            write_bytes(copy, original.read_bytes())


def _comparison_args(case_dir, material, lesion, tendency):
    inputs = case_dir / "input"
    return [
        "compare", "--materials", str(inputs / "materials.json"), "--example-rules", str(inputs / "rules.json"),
        "--reference-id", material, "--lesion-id", lesion, "--tendency-id", tendency,
        "--out", str(case_dir / "comparison"), "--seeds", *map(str, SEEDS),
        "--budget", str(BUDGET), "--population", str(SETTINGS["population_size"]),
        "--alpha", str(SETTINGS["mscea_hybrid_alpha"]), "--controls", str(SETTINGS["n_controls"]),
        "--max-displacement-px", str(SETTINGS["max_displacement_px_per_axis"]),
        "--margin-px", str(SETTINGS["margin_px"]), "--top-k", str(SETTINGS["top_k_per_method_seed"]),
    ]


def _engine_run(args, timings, stage, failures):
    diagnostics = StringIO()
    start = perf_counter()
    with redirect_stderr(diagnostics):
        status = engine_cli(args)
    timings[stage] = perf_counter() - start
    if status:
        message = f"{stage} CLI exited {status}"
        details = diagnostics.getvalue().strip()
        failures.append(f"{message}. {details}" if details else message)
    return status


def _run_case(case_key, entry, input_dir, case_dir, identity):
    result_dir = case_dir / "comparison"
    result_dir.mkdir(parents=True)
    _stage_inputs(input_dir, case_dir / "input")
    manifest_path = result_dir / "manifest.json"
    readback_path = result_dir / "readback.json"
    timings, failures = {}, []
    compare_status = _engine_run(_comparison_args(case_dir, *identity), timings, "compare", failures)
    manifest, report = {}, {}
    if compare_status == 0:
        manifest = load_json(manifest_path)
        _engine_run(["verify", "--manifest", str(manifest_path), "--out", str(readback_path)], timings, "verify", failures)
        start = perf_counter()
        try:
            audit(case_dir, cohort=True)
            report = load_json(case_dir / "audit.json")
            _validate(report["spacing_mm_rc"] == entry["spacing_mm_rc"] and
                      math.isclose(report["original_diameter_mm"], entry["baseline_diameter_mm"], rel_tol=0, abs_tol=1e-9),
                      "independent spacing or baseline differs from the input index")
            failures.extend(report["audit_failures"])
        except (OSError, ValueError, KeyError) as error:
            failures.append(f"Independent audit failed: {error}")
        timings["audit"] = perf_counter() - start
    if not report:
        report = {"audit_status": "failed", "audit_failures": failures, "clinical_review_status": "not_evaluated"}
        write_json(case_dir / "audit.json", report)
    if failures:
        print(f"{case_key}: {' | '.join(failures)}", file=sys.stderr)
    return CaseEvidence(case_key, entry, manifest, report, timings, readback_path.is_file(), failures)


def run_cohort(cohort_path, output):
    cohort_path, output = Path(cohort_path), Path(output)
    index, keys = _cohort(cohort_path)
    sources = {}
    for key in keys:
        case_dir = Path("cases") / key
        entry = index["cases"][key]
        _validate(Path(key).name == key and Path(entry["input_dir"]) == case_dir / "input",
                  f"{key}: unexpected cohort case key or input directory")
        comparison = output / case_dir / "comparison"
        _validate(not comparison.exists(), f"comparison evidence directory already exists: {comparison}")
        input_dir = cohort_path.parent / entry["input_dir"]
        sources[key] = input_dir, _validate_input(input_dir, entry)

    cases = {}
    for key, (input_dir, identity) in sources.items():
        cases[key] = _run_case(key, index["cases"][key], input_dir, output / "cases" / key, identity)
    primary_keys = index["primary_case_keys"]
    primary = [cases[key] for key in primary_keys]
    primary_totals = aggregate(primary)
    challenge = dict(index["protection_challenge"])
    if challenge["status"] == "selected":
        challenge["results_case_key"] = challenge["case_key"]
        challenge["included_in_primary"] = challenge["case_key"] in primary_keys
    summary = {
        "schema_version": "t3-msd-colon-cohort-results-1",
        "engineering_only": True,
        "audit_status": "failed" if any(case.failures for case in cases.values()) else "passed",
        "cohort_input_sha256": file_digest(cohort_path),
        "settings": SETTINGS,
        "environment": {
            "python": platform.python_version(),
            "numpy": version("numpy"),
            "scipy": version("scipy"),
            "pillow": version("pillow"),
            "OPENBLAS_NUM_THREADS": os.environ.get("OPENBLAS_NUM_THREADS"),
            "OMP_NUM_THREADS": os.environ.get("OMP_NUM_THREADS"),
        },
        "counting_basis": {
            "proposals": "A search evaluation of the identity proposal counts toward the 60 evaluations. The separately reported identity baseline adds no evaluation.",
            "returned_candidates": "Returned archives are counted per distinct case, method and seed; output cap is one per run.",
            "candidate_audit": "Physical diameters and pixel deltas come from the independent array readback; coverage records any unaudited returns.",
            "protected_pixels": "Protection covers every non-target annotated component. Protected checks use candidate returns on slices with nonempty protection.",
            "zero_result": "A run without returns retains its reason. Geometric rejection reasons account for invalid proposals within the run.",
            "intended_use": "Selected 2-D engineering comparisons under a per-slice numerical tendency. Clinical and qualitative review were not conducted.",
        },
        "primary_case_keys": primary_keys,
        "primary_totals": primary_totals,
        "primary_by_method": {method: aggregate(primary, method=method) for method in METHODS},
        "primary_by_seed": {str(seed): aggregate(primary, seed=seed) for seed in SEEDS},
        "cases": {key: summarize_case(case, primary=key in primary_keys) for key, case in cases.items()},
        "protection_challenge": challenge,
    }
    write_json(output / "summary.json", summary)
    return summary


def _commands(cohort, baseline, replay, report):
    module = ["python3", "-m", "examples.run_msd_colon_cohort"]
    environment = "OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 "
    return [
        environment + join([*module, "run", "--cohort", str(cohort), "--out", str(baseline)]),
        environment + join([*module, "reproduce", "--cohort", str(cohort), "--baseline", str(baseline),
                            "--out", str(replay), "--report", str(report)]),
    ]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run all indexed positive cases and write independent evidence and summary")
    replay = commands.add_parser("reproduce", help="run in a fresh directory and compare to a completed run")
    for command in (run, replay):
        command.add_argument("--cohort", type=Path, default=DEFAULT_COHORT)
        command.add_argument("--out", type=Path, required=True)
    replay.add_argument("--baseline", type=Path, required=True)
    replay.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "reproduce":
            first = load_json(args.baseline / "summary.json")
            _validate(args.baseline.resolve() != args.out.resolve() and first["cohort_input_sha256"] == file_digest(args.cohort),
                      "reproduction requires a distinct directory and the same cohort index")
        summary = run_cohort(args.cohort, args.out)
        print(args.out / "summary.json")
        if args.command == "reproduce":
            comparison = compare_repetitions(args.baseline, args.out, summary["cases"])
            write_json(args.report, {"schema_version": "t3-msd-colon-cohort-reproduction-1",
                                     "working_directory": "RegionAugmentationEngine/code",
                                     "environment": summary["environment"],
                                     "commands": _commands(args.cohort, args.baseline, args.out, args.report),
                                     **comparison})
            print(args.report)
            if not comparison["matches"] or first["audit_status"] != "passed":
                return 1
        return 0 if summary["audit_status"] == "passed" else 1
    except (OSError, ValueError, KeyError) as error:
        print(f"MSD Colon cohort: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
