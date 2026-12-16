"""Check patient grouping and source links in T5 research manifests.

The original JSON object contains an `assignments` array of patient_id/split
rows and an `originals` array of image_id/patient_id rows. The separate,
optional augmented JSON array contains image_id/source_image_id rows and may
also assert patient_id. Image rows may assert split. Use stable de-identified
patient and image IDs across all inputs. The check operates on these IDs and
source links and does not read or assess images.
"""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import sys


SPLITS = ("train", "validation", "test")


class ManifestError(ValueError):
    """A study manifest cannot be used to produce a consistent split."""


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ManifestError(f"duplicate JSON field {key!r}")
        result[key] = value
    return result


def _load_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    except (OSError, ValueError) as error:
        raise ManifestError(f"{path}: {error}") from error


def _check_fields(record, location, required, optional=()):
    if not isinstance(record, dict):
        raise ManifestError(f"{location} must be a JSON object")
    missing = set(required) - record.keys()
    if missing:
        raise ManifestError(f"{location} is missing fields: {', '.join(sorted(missing))}")
    unknown = record.keys() - set(required) - set(optional)
    if unknown:
        raise ManifestError(f"{location} has unknown fields: {', '.join(sorted(unknown))}")


def _rows(value, location):
    if not isinstance(value, list):
        raise ManifestError(f"{location} must be a JSON array")
    for index, row in enumerate(value):
        yield f"{location}[{index}]", row


def _identifier(row, key, location):
    value = row[key]
    if not isinstance(value, str) or not value or not value.isprintable() or value != value.strip():
        raise ManifestError(
            f"{location}.{key} must be a nonempty string with printable characters and no surrounding whitespace"
        )
    return value


def _check_declared_split(row, location, expected):
    if "split" in row and row["split"] != expected:
        raise ManifestError(f"{location}.split {row['split']!r} conflicts with the patient split {expected!r}")


def _patient_assignments(records):
    assignments = {}
    for location, row in _rows(records, "assignments"):
        _check_fields(row, location, ("patient_id", "split"))
        patient_id = _identifier(row, "patient_id", location)
        split = row["split"]
        if split not in SPLITS:
            raise ManifestError(f"{location}.split must be one of {', '.join(SPLITS)}")
        if patient_id in assignments:
            previous_split = assignments[patient_id]
            if previous_split != split:
                raise ManifestError(f"patient {patient_id!r} is assigned to both {previous_split!r} and {split!r}")
            raise ManifestError(f"duplicate assignment for patient {patient_id!r}")
        assignments[patient_id] = split
    return assignments


def _original_patients(records, assignments):
    original_patients = {}
    for location, row in _rows(records, "originals"):
        _check_fields(row, location, ("image_id", "patient_id"), ("split",))
        image_id = _identifier(row, "image_id", location)
        patient_id = _identifier(row, "patient_id", location)
        if image_id in original_patients:
            raise ManifestError(f"{location} repeats original image_id {image_id!r}")
        if patient_id not in assignments:
            raise ManifestError(f"{location} has no assignment for patient {patient_id!r}")
        _check_declared_split(row, location, assignments[patient_id])
        original_patients[image_id] = patient_id

    missing = assignments.keys() - set(original_patients.values())
    if missing:
        raise ManifestError(f"{len(missing)} assigned patient(s) lack original images, including {min(missing)!r}")
    return original_patients


def _training_augmentations(records, original_patients, assignments):
    augmentations = {}
    for location, row in _rows(records, "augmented"):
        _check_fields(row, location, ("image_id", "source_image_id"), ("patient_id", "split"))
        image_id = _identifier(row, "image_id", location)
        source_image_id = _identifier(row, "source_image_id", location)
        if image_id in original_patients or image_id in augmentations:
            raise ManifestError(f"{location} repeats image_id {image_id!r}")
        if source_image_id not in original_patients:
            raise ManifestError(
                f"{location}.source_image_id {source_image_id!r} does not identify an original image"
            )
        patient_id = original_patients[source_image_id]
        if "patient_id" in row and _identifier(row, "patient_id", location) != patient_id:
            raise ManifestError(
                f"{location}.patient_id {row['patient_id']!r} disagrees with source patient {patient_id!r}"
            )
        split = assignments[patient_id]
        if split != "train":
            raise ManifestError(
                f"{location} derives from a patient in {split!r}. Only train patients may be augmented"
            )
        _check_declared_split(row, location, split)
        augmentations[image_id] = {
            "image_id": image_id, "source_image_id": source_image_id, "patient_id": patient_id,
        }
    return [augmentations[image_id] for image_id in sorted(augmentations)]


def check_split(study, augmented_records, *, expected_original_split_sha256=None):
    """Validate JSON-decoded manifests and return grouped identifiers and counts."""
    _check_fields(study, "study", ("assignments", "originals"))
    assignments = _patient_assignments(study["assignments"])
    original_patients = _original_patients(study["originals"], assignments)

    patients_by_split = {split: [] for split in SPLITS}
    for patient_id in sorted(assignments):
        patients_by_split[assignments[patient_id]].append(patient_id)
    originals_by_split = {split: [] for split in SPLITS}
    for image_id, patient_id in sorted(original_patients.items()):
        originals_by_split[assignments[patient_id]].append({"image_id": image_id, "patient_id": patient_id})
    for split in ("train", "test"):
        if not originals_by_split[split]:
            raise ManifestError(f"split {split!r} requires at least one original patient")

    # Canonical original identifiers and their split determine the baseline digest.
    original_json = json.dumps(originals_by_split, sort_keys=True, separators=(",", ":"))
    original_digest = sha256(original_json.encode("utf-8")).hexdigest()
    if expected_original_split_sha256 is not None and original_digest != expected_original_split_sha256:
        raise ManifestError(f"original split SHA-256 differs from the expected baseline ({original_digest})")

    training_augmentations = _training_augmentations(augmented_records, original_patients, assignments)
    groups = {}
    for split in SPLITS:
        patients = patients_by_split[split]
        originals = originals_by_split[split]
        augmented = training_augmentations if split == "train" else []
        groups[split] = {
            "counts": {
                "patients": len(patients), "original_images": len(originals), "augmented_images": len(augmented),
            },
            "patient_ids": patients,
            "originals": originals,
            "augmented": augmented,
        }
    return {"schema_version": "t5-patient-split-1", "original_split_sha256": original_digest, "groups": groups}


def main(argv=None):
    parser = ArgumentParser(
        description="Check patient splits and augmentation sources in T5 research manifests. Output is JSON.",
        epilog=(
            "Include original patients in train and test. Validation is optional. Use the same original manifest "
            "and its original_split_sha256 when checking augmented data against a baseline."
        ),
    )
    parser.add_argument("study", type=Path, help="Original JSON object with assignments and originals arrays")
    parser.add_argument("--augmented", type=Path, help="JSON array of augmented images with source original image IDs")
    parser.add_argument(
        "--expected-original-split-sha256", help="Original split SHA-256 saved from the baseline report",
    )
    args = parser.parse_args(argv)

    try:
        study = _load_json(args.study)
        augmented = _load_json(args.augmented) if args.augmented is not None else []
        report = check_split(study, augmented, expected_original_split_sha256=args.expected_original_split_sha256)
    except ManifestError as error:
        parser.error(str(error))

    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
