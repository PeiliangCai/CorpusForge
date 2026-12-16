"""Save reproducible CT, masks, candidates and panels for two actual study outcomes."""

from argparse import ArgumentParser
from pathlib import Path
from shutil import copyfile
import sys

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from region_augmentation.io import InputError, load_json, write_json
from region_augmentation.localization import read_instances
from region_augmentation.materials import read_slice


_COLOR_REFERENCE = (255, 169, 63)
_COLOR_PREDICTION = (72, 182, 255)
_COLOR_CHANGE = (241, 102, 148)


def _candidate(task, arm, field):
    return next(
        ((attempt, candidate) for attempt in task.get(arm, {}).get("attempts", [])
         for candidate in attempt["assessments"] if candidate[field]),
        None,
    )


def _examples(report):
    for row in report["augmentation"]["slices"]:
        for task in row["tasks"]:
            reference = _candidate(task, "reference", "passes_independent_augmentation")
            prediction = _candidate(task, "prediction", "unsafe_change")
            if reference and prediction:
                yield "paired-reference-pass-prediction-fail", row["id"], reference, prediction
                break
        else:
            continue
        break
    for row in report["augmentation"]["slices"]:
        for task in row["tasks"]:
            if task["kind"] == "reference_negative_control" and (prediction := _candidate(task, "prediction", "unsafe_change")):
                yield "reference-negative-prediction-change", row["id"], None, prediction
                return


def _panels(path, content, case):
    tile = 300
    sheet = Image.new("RGB", (len(content) * (tile + 16) + 16, tile + 99), (18, 23, 30))
    draw = ImageDraw.Draw(sheet)
    draw.text((16, 12), f"{case}   |   Axial CT, fixed HU window [-160, 240]", fill=(236, 240, 247))
    for index, (title, data, contours) in enumerate(content):
        x = 16 + index * (tile + 16)
        draw.text((x, 42), title, fill=(236, 240, 247))
        image = np.rint(np.clip((data.astype(float) + 160) / 400, 0, 1) * 255).astype(np.uint8)
        rgb = np.repeat(image[:, :, None], 3, axis=2)
        for mask, color in contours:
            rgb[mask & ~ndimage.binary_erosion(mask)] = color
        sheet.paste(Image.fromarray(rgb).resize((tile, tile), Image.Resampling.NEAREST), (x, 65))
    draw.text((16, tile + 77), "Orange: independent reference   Blue: model label   Pink: changed CT pixels",
              fill=(236, 240, 247))
    sheet.save(path)


def render_examples(evaluation, inputs, references, prediction_dir, artifact_dir, out):
    report, ct_inputs, gt = map(load_json, (evaluation, inputs, references))
    inputs_by_id = {row["id"]: row for row in ct_inputs["cases"]}
    references_by_id = {row["id"]: row for row in gt["cases"]}
    scores_by_id = {row["id"]: row for row in report["localization"]["slices"]}
    for label, case, reference_run, prediction_run in _examples(report):
        place = out / label
        place.mkdir(parents=True, exist_ok=True)
        ct_path = inputs.parent / inputs_by_id[case]["image_path"]
        ref_path = references.parent / references_by_id[case]["reference_path"]
        pred_path = prediction_dir / scores_by_id[case]["prediction_artifact"]["path"]
        raw = read_slice(ct_path, allow_unannotated=True)
        reference = read_instances(ref_path, raw.image.shape)
        predicted = read_instances(pred_path, raw.image.shape)
        for source, destination in ((ct_path, "ct-original.npz"), (ref_path, "independent-reference.npz"),
                                    (pred_path, "frozen-prediction.npz")):
            copyfile(source, place / destination)
        content = [("Original CT", raw.image, []),
                   ("Independent reference", raw.image, [(reference != 0, _COLOR_REFERENCE)]),
                   ("Frozen localization", raw.image, [(predicted != 0, _COLOR_PREDICTION)])]
        review = {"case_slice_id": case, "localization": scores_by_id[case], "candidate_arms": {}}
        for arm, run, color in (("reference", reference_run, _COLOR_REFERENCE), ("prediction", prediction_run, _COLOR_PREDICTION)):
            if run is None:
                continue
            attempt, assessment = run
            candidate_file = artifact_dir / attempt["candidate_directory"] / assessment["candidate_artifacts"]["slice"]["path"]
            candidate = read_slice(candidate_file)
            if candidate.sha256 != assessment["candidate_file_sha256"]:
                raise InputError("study candidate changed before illustration")
            candidate_name = f"{arm}-candidate.npz"
            copyfile(candidate_file, place / candidate_name)
            contours = [(candidate.image != raw.image, _COLOR_CHANGE), (candidate.labels != 0, color)]
            content.append((f"{arm.capitalize()}-driven candidate", candidate.image, contours))
            review["candidate_arms"][arm] = {"file": candidate_name, "seed": attempt["seed"], "assessment": assessment}
        _panels(place / "review.png", content, case)
        write_json(place / "review.json", review)


def main():
    parser = ArgumentParser(description=__doc__)
    for option in ("evaluation", "inputs", "references", "prediction-dir", "artifact-dir", "out"):
        parser.add_argument(f"--{option}", required=True, type=Path)
    args = parser.parse_args()
    render_examples(args.evaluation, args.inputs, args.references, args.prediction_dir, args.artifact_dir, args.out)


if __name__ == "__main__":
    main()
