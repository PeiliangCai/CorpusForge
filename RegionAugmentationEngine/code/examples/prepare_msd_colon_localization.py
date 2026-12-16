"""Materialize the fixed MSD colon development, CT-only, and reference inputs."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path

import nibabel as nib
import numpy as np
from scipy import ndimage

from examples.prepare_msd_colon import _canonical_volume, _dataset_provenance, _display_plane, _label_planes, _write_json
from examples.prepare_msd_colon_cohort import DATASET_MEMBER, _digest, _source_member


EVIDENCE = Path(__file__).resolve().parents[1] / "evidence" / "functional-stage" / "localization"
DEVELOPMENT_INDEX = EVIDENCE / "sources" / "development-members.json"
CT_INDEX = EVIDENCE / "sources" / "ct-only-members.json"
REFERENCE_INDEX = EVIDENCE / "sources" / "reference-members.json"
DEVELOPMENT_ROLES = {
    "colon_219": "fit", "colon_207": "fit", "colon_215": "fit", "colon_194": "fit", "colon_098": "fit",
    "colon_086": "fit", "colon_120": "fit", "colon_075": "fit", "colon_175": "fit",
    "colon_008": "tune", "colon_108": "tune", "colon_104": "tune",
}
DEVELOPMENT_RELEASE_INDICES = (0, 1, 2, 3, 4, 5, 9, 10, 11, 12, 13, 14)
STUDY_CASES = ("colon_051", "colon_032", "colon_143")
STUDY_RELEASE_INDICES = (6, 7, 8)
SELECTION_PROTOCOL = (
    "Take release training-list entries at zero-based positions 6, 7, and 8. "
    "Keep every NIfTI acquisition plane after axial RAS canonical reorientation in increasing voxel z order. "
    "No slice selection depends on tumor annotations or model output."
)


def _case_members(cache_dir, index_path, release_indices, case_ids, kinds, *, fetch):
    archive = json.loads(index_path.read_bytes())
    if archive.get("schema_version") != "t3-msd-colon-archive-members-1":
        raise ValueError("unrecognized MSD archive member index version")
    dataset_path = _source_member(cache_dir, archive, archive["members"][DATASET_MEMBER], fetch=fetch)
    dataset = json.loads(dataset_path.read_bytes())
    if dataset["name"] != "Colon" or dataset["labels"] != {"0": "background", "1": "colon cancer primaries"}:
        raise ValueError("unexpected MSD colon release or label encoding")

    cases = {}
    for release_index, case_id in zip(release_indices, case_ids, strict=True):
        entry = dataset["training"][release_index]
        paths = []
        for kind in kinds:
            relative = entry[kind].removeprefix("./")
            if Path(relative).name != f"{case_id}.nii.gz":
                raise ValueError(f"unexpected public case at training index {release_index}")
            member = archive["members"][f"Task10_Colon/{relative}"]
            paths.append(_source_member(cache_dir, archive, member, fetch=fetch))
        cases[case_id] = tuple(paths)
    return cases, dataset


def development_pairs(cache_dir, index_path=DEVELOPMENT_INDEX, *, fetch=False):
    pairs, _ = _case_members(
        cache_dir, index_path, DEVELOPMENT_RELEASE_INDICES, DEVELOPMENT_ROLES, ("image", "label"), fetch=fetch,
    )
    return pairs


def _axial_id(case_id, axial_index):
    return f"{case_id}-axial-{axial_index:04d}"


def _source_provenance(dataset, index_path):
    return {**_dataset_provenance(dataset), "archive_members_sha256": _digest(index_path)}


def prepare_ct(cache_dir, output_dir, *, fetch=False):
    cases, dataset = _case_members(cache_dir, CT_INDEX, STUDY_RELEASE_INDICES, STUDY_CASES, ("image",), fetch=fetch)
    images_dir = output_dir / "slices"
    images_dir.mkdir(parents=True, exist_ok=True)
    rows, geometry = [], {}
    for (case_id, (path,)), release_index in zip(cases.items(), STUDY_RELEASE_INDICES, strict=True):
        image = _canonical_volume(nib.load(path))
        volume = np.asanyarray(image.dataobj)
        x_spacing, y_spacing, _ = nib.affines.voxel_sizes(image.affine)
        spacing = np.array((y_spacing, x_spacing), dtype=np.float64)
        source_hash = _digest(path)
        geometry[case_id] = {
            "release_index_zero_based": release_index,
            "canonical_ras_shape_xyz": list(image.shape),
            "canonical_ras_affine": image.affine.tolist(),
            "ct_source_sha256": source_hash,
        }
        for axial_index in range(image.shape[2]):
            identifier = _axial_id(case_id, axial_index)
            output_path = images_dir / f"{identifier}.npz"
            plane = np.ascontiguousarray(_display_plane(volume[:, :, axial_index]))
            if not np.isfinite(plane).all():
                raise ValueError(f"invalid CT intensities at {identifier}")
            np.savez_compressed(output_path, image=plane, spacing_mm=spacing)
            rows.append({
                "id": identifier, "source_id": case_id, "axial_index": axial_index, "cancer_type": "colon",
                "modality": "CT", "scope": "single-axial-slice", "dataset": "msd-task10-colon",
                "image_path": output_path.relative_to(output_dir).as_posix(), "image_sha256": _digest(output_path),
                "ct_source_sha256": source_hash,
            })
    manifest = output_dir / "inputs.json"
    _write_json(manifest, {
        "schema_version": "t3-localization-inputs-1", "selection_protocol": SELECTION_PROTOCOL,
        "provenance": {
            **_source_provenance(dataset, CT_INDEX),
            "grid": "Radiological row/column display of RAS axial voxels, no interpolation of the exported grid.",
            "per_source_3d_geometry": geometry,
        },
        "cases": rows,
    })
    return manifest


def _verified_prediction_seal(ct_manifest, prediction_manifest):
    ct_bytes = ct_manifest.read_bytes()
    ct = json.loads(ct_bytes)
    prediction_bytes = prediction_manifest.read_bytes()
    prediction = json.loads(prediction_bytes)
    if (ct.get("schema_version") != "t3-localization-inputs-1"
            or prediction.get("schema_version") != "t3-localization-predictions-1"
            or prediction.get("input_manifest_sha256") != sha256(ct_bytes).hexdigest()
            or prediction.get("protocol_sha256") != _digest(EVIDENCE / "protocol.json")
            or prediction.get("phase") != "predictions_frozen"):
        raise ValueError("a sealed prediction receipt covering this CT manifest is required")
    ct_rows = ct["cases"]
    prediction_rows = prediction["cases"]
    ct_identity = [(row["id"], row["source_id"], row["image_sha256"]) for row in ct_rows]
    prediction_identity = [(row["id"], row["source_id"], row["source_sha256"]) for row in prediction_rows]
    if not ct_identity or ct_identity != prediction_identity:
        raise ValueError("prediction receipt must cover every CT image in fixed order")
    for ct_row, pred_row in zip(ct_rows, prediction_rows, strict=True):
        if _digest(ct_manifest.parent / ct_row["image_path"]) != ct_row["image_sha256"]:
            raise ValueError(f"CT image changed after prediction at {ct_row['id']}")
        if pred_row["status"] in ("predicted", "empty"):
            artifact = pred_row["label_artifact"]
            if _digest(prediction_manifest.parent / artifact["path"]) != artifact["sha256"]:
                raise ValueError(f"prediction artifact changed after freeze at {pred_row['id']}")
        elif pred_row["status"] != "failed" or not pred_row.get("diagnostic"):
            raise ValueError(f"invalid inference status in prediction receipt at {pred_row['id']}")
    completed_at = datetime.fromisoformat(prediction["completed_at_utc"])
    if completed_at.tzinfo is None or not completed_at < datetime.now(timezone.utc):
        raise ValueError("predictions must be frozen before references are revealed")
    return ct, prediction_bytes


def prepare_references(cache_dir, output_dir, ct_manifest, prediction_manifest, *, fetch=False):
    ct, prediction_bytes = _verified_prediction_seal(ct_manifest, prediction_manifest)
    for blinded_path in (ct_manifest, prediction_manifest):
        blind_root = blinded_path.parent.resolve()
        for reference_path in (cache_dir.resolve(), output_dir.resolve()):
            if reference_path.is_relative_to(blind_root) or blind_root.is_relative_to(reference_path):
                raise ValueError("reference files must be separate from CT inputs and predictions")
    cases, dataset = _case_members(
        cache_dir, REFERENCE_INDEX, STUDY_RELEASE_INDICES, STUDY_CASES, ("label",), fetch=fetch,
    )
    output_masks = output_dir / "slices"
    output_masks.mkdir(parents=True, exist_ok=True)
    rows = []
    geometry = ct["provenance"]["per_source_3d_geometry"]
    for case_id, (path,) in cases.items():
        reference = _canonical_volume(nib.load(path))
        expected = geometry[case_id]
        if list(reference.shape) != expected["canonical_ras_shape_xyz"] or not np.allclose(
            reference.affine, expected["canonical_ras_affine"], rtol=0, atol=1e-5,
        ):
            raise ValueError(f"reference does not match the frozen native CT grid for {case_id}")
        masks, _ = _label_planes(reference)
        raw_reference_sha256 = _digest(path)
        for axial_index in range(reference.shape[2]):
            identifier = _axial_id(case_id, axial_index)
            components, _ = ndimage.label(_display_plane(masks[:, :, axial_index]) != 0, structure=np.ones((3, 3)))
            mask_path = output_masks / f"{identifier}.npz"
            np.savez_compressed(mask_path, lesion_labels=components.astype(np.int32, copy=False))
            rows.append({
                "id": identifier, "reference_path": mask_path.relative_to(output_dir).as_posix(),
                "reference_sha256": _digest(mask_path), "reference_source_sha256": raw_reference_sha256,
            })
    if [row["id"] for row in rows] != [row["id"] for row in ct["cases"]]:
        raise ValueError("independent references do not cover all frozen CT inputs")
    manifest = output_dir / "references.json"
    _write_json(manifest, {
        "schema_version": "t3-localization-references-1",
        "prediction_freeze_sha256": sha256(prediction_bytes).hexdigest(),
        "released_at_utc": datetime.now(timezone.utc).isoformat(),
        "provenance": {**_source_provenance(dataset, REFERENCE_INDEX), "instances": "8-connected native axial components"},
        "cases": rows,
    })
    return manifest


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="phase", required=True)
    for phase in ("development", "ct-only", "references"):
        phase_parser = subs.add_parser(phase)
        phase_parser.add_argument("--cache-dir", type=Path, required=True)
        phase_parser.add_argument("--fetch", action="store_true")
        if phase != "development":
            phase_parser.add_argument("--output-dir", type=Path, required=True)
        if phase == "references":
            phase_parser.add_argument("--ct-inputs", type=Path, required=True)
            phase_parser.add_argument("--predictions", type=Path, required=True)
    return parser


def main():
    args = _parser().parse_args()
    if args.phase == "development":
        pairs = development_pairs(args.cache_dir, fetch=args.fetch)
        print(f"Verified {len(pairs)} MSD development CT and label pairs.")
    elif args.phase == "ct-only":
        print(prepare_ct(args.cache_dir, args.output_dir, fetch=args.fetch))
    else:
        print(prepare_references(args.cache_dir, args.output_dir, args.ct_inputs, args.predictions, fetch=args.fetch))


if __name__ == "__main__":
    main()
