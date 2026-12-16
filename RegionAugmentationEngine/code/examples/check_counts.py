"""Reproduce the A05 fixed-count exercise with simulated T4 selections."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from region_augmentation.io import write_json
from region_augmentation.ledger import BatchLedger


def reproduce_counts():
    context = {
        "batch_id": "engineering-a05-fixed-count",
        "binding": {
            "config_revision": 1,
            "model_version": "engineering-a05-count-1",
            "rules_version": "engineering-a05-count-1",
        },
        "target_count": 100, "candidate_limit": 130,
        "materials_digest": "simulated-a05-materials-1", "engineering_only": True,
    }

    def generated(round_id, count):
        return {
            "candidates": [
                {"candidate_id": f"{round_id}-candidate-{i + 1}", "tendency_id": "a05",
                 "unchanged": False}
                for i in range(count)
            ],
            "material_available": True,
            "details": {"source": "simulated_count_exercise"},
        }

    evidence = {
        "schema_version": "t3-a05-count-evidence-1",
        "feedback_source": "simulated_t4",
        "batch_id": context["batch_id"],
        "engineering_only": True,
        "target_pair_count": 100,
        "candidate_limit": 130,
        "rounds": [],
    }
    with TemporaryDirectory(prefix="corpusforge-a05-") as folder:
        ledger = BatchLedger(Path(folder) / "batch.sqlite", context=context)
        for round_id, requested, selected in (("initial", 100, 80), ("supplement", 40, 18)):
            result = ledger.run_round(
                round_id, request={"round_id": round_id}, requested_count=requested,
                generate=lambda count: generated(round_id, count),
            )
            pending = ledger.status()
            feedback = {
                "batch_id": context["batch_id"], "binding": context["binding"],
                "simulated_t4": True,
                "selected": [
                    {"candidate_id": candidate["candidate_id"], "pair_id": f"{round_id}-pair-{i + 1}"}
                    for i, candidate in enumerate(result["candidates"][:selected])
                ],
            }
            status = ledger.record_feedback(round_id, feedback)
            evidence["rounds"].append({
                "round_id": round_id,
                "requested_count": requested,
                "allocated_count": result["allocated_count"],
                "generated_candidate_count": status["rounds"][-1]["generated_candidate_count"],
                "selected_count": status["rounds"][-1]["selected_count"],
                "running_missing_count": status["missing_count"],
                "running_remaining_candidate_limit": status["remaining_candidate_limit"],
                "stop_reason_before_feedback": pending["stop_reason"],
            })
        evidence["final"] = {
            key: status[key] for key in (
                "generated_candidate_count", "selected_count", "missing_count",
                "remaining_candidate_limit", "stop_reason",
            )
        }
    expected = {
        "generated_candidate_count": 130, "selected_count": 98, "missing_count": 2,
        "remaining_candidate_limit": 0, "stop_reason": "candidate_limit_reached",
    }
    if evidence["final"] != expected:
        raise RuntimeError(f"A05 ledger totals differed from the fixed-count case: {evidence['final']}")
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="write the JSON evidence to a file")
    args = parser.parse_args()
    evidence = reproduce_counts()
    if args.out is not None:
        write_json(args.out, evidence)
    else:
        print(json.dumps(evidence, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
