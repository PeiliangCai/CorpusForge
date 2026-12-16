"""Run the frozen CT-only stage or score the later independent references."""

from argparse import ArgumentParser
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from region_augmentation.localization_study import evaluate_study, freeze_predictions


def main():
    parser = ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="phase", required=True)
    predict = modes.add_parser("predict", help="run CT-only inference and freeze the predictions")
    evaluate = modes.add_parser("evaluate", help="score the frozen predictions against the disclosed references")
    for mode in (predict, evaluate):
        mode.add_argument("--inputs", required=True, type=Path)
        mode.add_argument("--protocol", required=True, type=Path)
        mode.add_argument("--out", required=True, type=Path)
    predict.add_argument("--model", required=True, type=Path)
    evaluate.add_argument("--predictions", required=True, type=Path)
    evaluate.add_argument("--references", required=True, type=Path)
    evaluate.add_argument("--artifacts", required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.phase == "predict":
            result = freeze_predictions(args.inputs, args.model, args.protocol, args.out)
        else:
            result = evaluate_study(args.inputs, args.predictions, args.references, args.protocol, args.out,
                                    artifacts_root=args.artifacts)
    except (OSError, ValueError) as error:
        print(f"T3 localization study: {error}", file=sys.stderr)
        return 2
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
