"""Exercise two production-style rounds using explicitly simulated T4 feedback."""

from argparse import ArgumentParser
from pathlib import Path

from region_augmentation.__main__ import main
from region_augmentation.io import load_json, write_json


def _call(*arguments):
    if main([str(argument) for argument in arguments]) != 0:
        raise RuntimeError(f"unexpected result in {' '.join(map(str, arguments))}")


def replay(inputs, output):
    common = ("--materials", inputs / "materials.json", "--example-rules", inputs / "rules.json", "--out", output,
              "--method", "hybrid", "--budget", 60, "--population", 10, "--batch-id", "two-round-engineering")
    for round_id, seed, selection_limit in (("initial", 11, 2), ("replenishment", 37, 2)):
        round_args = ("batch", *common, "--round-id", round_id, "--seed", seed, "--count", 4)
        _call(*round_args)
        before_feedback = load_json(output / "status.json")
        before_path = output / f"{round_id}-before-feedback.json"
        if not before_path.exists():
            write_json(before_path, before_feedback)
        _call(*round_args)
        if load_json(output / "status.json") != before_feedback:
            raise RuntimeError("repeating a submitted round changed its counts")
        round_record = next(row for row in before_feedback["rounds"] if row["round_id"] == round_id)
        manifest = output / round_record["details"]["manifest"]
        feedback_path = output / f"{round_id}-feedback.json"
        _call("verify", "--manifest", manifest, "--out", output / f"{round_id}-readback.json", "--feedback-out", feedback_path)
        feedback = load_json(feedback_path)
        feedback["selected"] = feedback["selected"][:selection_limit]
        feedback["source"] = {"producer": "T4 simulation", "review_record_ref": f"{round_id}-readback.json"}
        feedback["simulation_note"] = "工程模拟 T4 从独立数值与空间读回符合的候选中最多选择两条。"
        write_json(feedback_path, feedback)
        _call("feedback", "--out", output, "--round-id", round_id, "--input", feedback_path)
        after_feedback = load_json(output / "status.json")
        _call("feedback", "--out", output, "--round-id", round_id, "--input", feedback_path)
        if load_json(output / "status.json") != after_feedback:
            raise RuntimeError("repeating feedback changed its counts")
        after_path = output / f"{round_id}-after-feedback.json"
        if not after_path.exists():
            write_json(after_path, after_feedback)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    replay(args.inputs, args.out)
