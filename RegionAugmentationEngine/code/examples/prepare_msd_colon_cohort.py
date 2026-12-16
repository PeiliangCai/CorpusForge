"""Prepare the fixed MSD Task10_Colon slice cohort from the code directory.

Run `python3 -m examples.prepare_msd_colon_cohort --source-dir /tmp/msd-colon --fetch`
with the runtime requirements and optional nibabel installed. Omit `--fetch`
when the verified archive members are already cached outside the repository.
"""

from __future__ import annotations

import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path
import tarfile
from tempfile import NamedTemporaryFile
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import nibabel as nib
import numpy as np

from examples.prepare_msd_colon import (
    CASE_ID as LEGACY_CASE_ID,
    PRIMARY_SLICE_SELECTION,
    _canonical_pair,
    _canonical_volume,
    _dataset_provenance,
    _display_ct,
    _display_geometry,
    _label_components,
    _label_planes,
    _primary_index,
    _slice_at,
    _slice_geometry,
    _write_json,
    _write_positive_input,
    _write_slice,
)


DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "evidence" / "msd-colon-cohort"
MEMBER_INDEX_NAME = "archive-members.json"
DATASET_MEMBER = "Task10_Colon/dataset.json"
PRIMARY_CASE_KEYS = ("colon_207", "colon_215", "colon_194", "colon_098", "colon_086")
PRIMARY_INDICES = tuple(range(1, len(PRIMARY_CASE_KEYS) + 1))
FALLBACK_INDICES = tuple(range(6, 16))
MIN_PROTECTED_COMPONENT_PIXELS = 16
CONTROL_KEY = f"{PRIMARY_CASE_KEYS[0]}-no-annotation"
TARGET_RULE = "层内取最大二维 8 连通分量作为目标，平局取输出行优先扫描较早者，保留其余标注分量。"
CHALLENGE_SELECTION = (
    "按公开训练清单顺序，选第一例有任意轴位层含至少两个各不少于 16 像素的二维 8 连通分量。"
    "仅在该例符合条件的层中取总标注面积最大者，平局取 RAS 体素层索引较低者。" + TARGET_RULE
)
CONTROL_SELECTION = "取与首个主病例最大正标注面积层距离最近的全零标注轴位层，平局取 RAS 体素层索引较低者。"
CONTROL_SCOPE = "该轴位层的 MSD Task10_Colon 来源标签全部为 0。此记录只描述数据集在这一层的标注范围。"


def _digest(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def _fetch_tar_member(archive, member):
    start, end = member["inclusive_byte_range"]
    header = member["tar_header_byte_offset"]
    expected_size = end - header + 1
    if header % tarfile.BLOCKSIZE or start - header != tarfile.BLOCKSIZE or member["size_bytes"] != end - start + 1:
        raise ValueError(f"misaligned tar range for {member['member_name']}")
    query = urlencode({"versionId": archive["version_id"], "corpusforge_range": f"{header}-{end}"})
    request = Request(
        f"{archive['url']}?{query}",
        headers={"Range": f"bytes={header}-{end}", "If-Match": archive["etag"]},
    )
    with urlopen(request, timeout=60) as response:
        expected = f"bytes {header}-{end}/{archive['size_bytes']}"
        if (response.status != 206 or response.headers.get("Content-Range") != expected
                or response.headers.get("ETag") != archive["etag"]
                or response.headers.get("x-amz-version-id") != archive["version_id"]):
            raise ValueError(f"unexpected archive version or byte range for {member['member_name']}")
        data = response.read(expected_size + 1)
    if len(data) != expected_size:
        raise ValueError(f"unexpected response size for {member['member_name']}")
    tar_info = tarfile.TarInfo.frombuf(data[:tarfile.BLOCKSIZE], "utf-8", "strict")
    if not tar_info.isreg() or tar_info.name != member["member_name"] or tar_info.size != member["size_bytes"]:
        raise ValueError(f"unexpected tar header for {member['member_name']}")
    payload = memoryview(data)[tarfile.BLOCKSIZE:]
    if sha256(payload).hexdigest() != member["sha256"]:
        raise ValueError(f"unexpected SHA-256 for {member['member_name']}")
    return payload


def _source_member(source_dir, archive, member, *, fetch):
    path = source_dir / member["local_name"]
    if path.is_file():
        if path.stat().st_size != member["size_bytes"] or _digest(path) != member["sha256"]:
            raise ValueError(f"unexpected size or SHA-256 for {path}")
        return path
    if not fetch:
        raise FileNotFoundError(f"missing {path}; supply the verified file or use --fetch")
    payload = _fetch_tar_member(archive, member)
    source_dir.mkdir(parents=True, exist_ok=True)
    temporary = NamedTemporaryFile(dir=source_dir, delete=False)
    temporary_path = Path(temporary.name)
    try:
        with temporary:
            temporary.write(payload)
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)
    return path


def _entry_member(archive, entry, kind):
    return archive["members"][f"Task10_Colon/{entry[kind].removeprefix('./')}"]


def _case_volumes(source_dir, archive, entry, *, fetch):
    members = {kind: _entry_member(archive, entry, kind) for kind in ("image", "label")}
    image_path, label_path = (
        _source_member(source_dir, archive, member, fetch=fetch) for member in members.values()
    )
    case_archive = {field: archive[field] for field in ("url", "etag", "version_id", "size_bytes")}
    case_archive["members"] = {"dataset": archive["members"][DATASET_MEMBER], **members}
    return _canonical_pair(image_path, label_path), case_archive


def _protection_indices(data, counts):
    qualifying = []
    for index in np.flatnonzero(counts >= 2 * MIN_PROTECTED_COMPONENT_PIXELS).tolist():
        _, areas = _label_components(data[:, :, index])
        if np.count_nonzero(areas >= MIN_PROTECTED_COMPONENT_PIXELS) >= 2:
            qualifying.append(index)
    return qualifying


def _nearest_unannotated(counts, primary_index):
    unannotated = np.flatnonzero(counts == 0)
    if not len(unannotated):
        raise ValueError("control source has no wholly unannotated axial plane")
    distance = np.abs(unannotated - primary_index)
    tied = unannotated[distance == distance.min()].tolist()
    return tied[0], tied


def _case_id(entry):
    return Path(entry["image"]).name.removesuffix(".nii.gz")


def _slice_record(root, input_dir, material_id, source):
    section = source["slice"]
    return {
        "case_key": source["case_key"],
        "case_id": source["case_id"],
        "training_entry_zero_based_index": source["training_entry_zero_based_index"],
        "input_dir": input_dir.relative_to(root).as_posix(),
        "material_id": material_id,
        "axial_index_zero_based": section["axial_index_zero_based"],
        "annotated_pixels": section["annotated_pixels"],
        "annotated_area_mm2": section["annotated_area_mm2"],
        "component_sizes_in_label_order": section["component_sizes_in_label_order"],
        "shape_rc": section["shape_rc"],
        "spacing_mm_rc": section["spacing_mm_rc"],
        "slice_sha256": section["sha256"],
        "input_sha256": {
            name: _digest(input_dir / name) for name in ("materials.json", "rules.json", "source.json", "slice.npz")
        },
    }


def _write_case(root, dataset, volumes, data, counts, case_archive, training_index, selected, *, eligible=None):
    case_id = _case_id(dataset["training"][training_index])
    case_key = case_id if eligible is None else f"{case_id}-protection"
    role = "primary" if eligible is None else "protection_challenge"
    if volumes[2].shape[:2] != (512, 512):
        raise ValueError(f"{case_key} has an axial grid other than the prespecified 512×512")
    input_dir = root / "cases" / case_key / "input"
    material_id, baseline, interval = _write_positive_input(
        input_dir, dataset, volumes, _slice_at(volumes[2], data, counts, selected), case_archive,
        case_id=case_id, case_key=case_key, training_index=training_index,
        selection=PRIMARY_SLICE_SELECTION if eligible is None else CHALLENGE_SELECTION, eligible=eligible,
    )
    source = json.loads((input_dir / "source.json").read_bytes())
    section = source["slice"]
    pixel_area = float(np.prod(section["spacing_mm_rc"]))
    return {
        **_slice_record(root, input_dir, material_id, source),
        "role": role,
        "target_label": section["target_label"],
        "protected_labels": section["protected_labels"],
        "component_areas_mm2_in_label_order": [size * pixel_area for size in section["component_sizes_in_label_order"]],
        "baseline_diameter_mm": baseline,
        "closed_interval_mm": interval,
    }


def _write_control(root, dataset, volumes, counts, case_archive, primary):
    primary_index = primary["axial_index_zero_based"]
    index, tied = _nearest_unannotated(counts, primary_index)
    image = _display_ct(volumes[2], index)
    spacing, ras_from_display, original_from_display = _display_geometry(volumes, image.shape)
    axial_position = nib.affines.apply_affine(ras_from_display, [0, 0, index])[2]
    input_dir = root / "control" / "input"
    path, digest = _write_slice(input_dir, image, np.zeros(image.shape, dtype=np.int32), spacing)
    material_id = f"{CONTROL_KEY}-axial-{index}"
    _write_json(input_dir / "materials.json", {
        "schema_version": "t3-materials-1",
        "materials": [{
            "id": material_id,
            "slice": path.name,
            "material_kind": "annotated_axial_ct",
            "scope": "single_axial_slice",
            "modality": "CT",
            "provenance": "source.json",
            "annotation_source": "MSD Task10_Colon",
            "original_description": CONTROL_SCOPE,
            "lesions": [],
        }],
    })
    rules = json.loads((root / primary["input_dir"] / "rules.json").read_bytes())
    rules["task_id"] = f"msd-{CONTROL_KEY.replace('_', '-')}-single-slice"
    _write_json(input_dir / "rules.json", rules)
    source = {
        **_dataset_provenance(dataset),
        "modifications": "从同网格体数据抽取一个轴位平面，同步调整 CT 和标注显示方向，保留 CT 原强度精度和全零标注。该切片派生数据沿用 CC BY-SA 4.0。",
        "archive": case_archive,
        "case_key": CONTROL_KEY,
        "case_id": primary["case_id"],
        "training_entry_zero_based_index": primary["training_entry_zero_based_index"],
        "training_entry": dataset["training"][primary["training_entry_zero_based_index"]],
        "annotation_scope": CONTROL_SCOPE,
        "slice": {
            "path": path.name,
            "sha256": digest,
            "selection": CONTROL_SELECTION,
            "axial_index_zero_based": index,
            "reference_max_annotated_axial_index_zero_based": primary_index,
            "axial_index_distance": abs(index - primary_index),
            "nearest_unannotated_tied_indices_zero_based": tied,
            "annotated_pixels": 0,
            "annotated_area_mm2": 0.0,
            "component_sizes_in_label_order": [],
            "target_label": None,
            "protected_labels": [],
            **_slice_geometry(volumes, image, spacing, ras_from_display, original_from_display, axial_position),
        },
    }
    _write_json(input_dir / "source.json", source)
    return {
        **_slice_record(root, input_dir, material_id, source),
        "reference_primary_case_key": primary["case_key"],
        "reference_max_annotated_axial_index_zero_based": primary_index,
        "annotation_scope": CONTROL_SCOPE,
    }


def _scan_challenge(searched, case_id, training_index, label_member, data, counts):
    eligible = _protection_indices(data, counts)
    searched.append({
        "case_id": case_id,
        "training_entry_zero_based_index": training_index,
        "label_archive_member": label_member,
        "eligible_axial_indices_zero_based": eligible,
        "eligible_axial_annotated_pixels": [int(counts[index]) for index in eligible],
    })
    return max(eligible, key=lambda index: (counts[index], -index), default=None), eligible


def _fallback_challenge(root, dataset, source_dir, archive, searched, *, fetch):
    for training_index in FALLBACK_INDICES:
        entry = dataset["training"][training_index]
        label_member = _entry_member(archive, entry, "label")
        path = _source_member(source_dir, archive, label_member, fetch=fetch)
        data, counts = _label_planes(_canonical_volume(nib.load(path)))
        selected, eligible = _scan_challenge(searched, _case_id(entry), training_index, label_member, data, counts)
        if selected is not None:
            volumes, case_archive = _case_volumes(source_dir, archive, entry, fetch=fetch)
            return _write_case(root, dataset, volumes, data, counts, case_archive, training_index, selected, eligible=eligible)
    return None


def prepare(source_dir, output_dir, *, fetch=False, member_index=DEFAULT_OUTPUT / MEMBER_INDEX_NAME):
    archive = json.loads(member_index.read_bytes())
    if archive["schema_version"] != "t3-msd-colon-archive-members-1":
        raise ValueError("unrecognized MSD archive member index version")
    dataset_file = _source_member(source_dir, archive, archive["members"][DATASET_MEMBER], fetch=fetch)
    dataset = json.loads(dataset_file.read_bytes())
    training = dataset["training"]
    if tuple(_case_id(entry) for entry in training[:6]) != (LEGACY_CASE_ID, *PRIMARY_CASE_KEYS):
        raise ValueError("verified dataset does not list the prespecified cases in the required training order")

    cases, searched = {}, []
    challenge = None
    for training_index, case_key in zip(PRIMARY_INDICES, PRIMARY_CASE_KEYS):
        entry = training[training_index]
        volumes, case_archive = _case_volumes(source_dir, archive, entry, fetch=fetch)
        data, counts = _label_planes(volumes[3])
        primary_index = _primary_index(counts)
        primary = _write_case(output_dir, dataset, volumes, data, counts, case_archive, training_index, primary_index)
        cases[case_key] = primary
        if training_index == PRIMARY_INDICES[0]:
            control = _write_control(output_dir, dataset, volumes, counts, case_archive, primary)
        if challenge is None:
            selected, eligible = _scan_challenge(
                searched, case_key, training_index, case_archive["members"]["label"], data, counts,
            )
            if selected is not None:
                challenge = primary if selected == primary_index else _write_case(
                    output_dir, dataset, volumes, data, counts, case_archive, training_index, selected, eligible=eligible,
                )
    if challenge is None:
        challenge = _fallback_challenge(output_dir, dataset, source_dir, archive, searched, fetch=fetch)
    if challenge is not None:
        cases.setdefault(challenge["case_key"], challenge)

    first = cases[PRIMARY_CASE_KEYS[0]]
    first_source = json.loads((output_dir / first["input_dir"] / "source.json").read_bytes())
    plan = first_source["prespecified_comparison"]
    del plan["closed_interval_mm"]
    cohort = {
        "schema_version": "t3-msd-colon-cohort-inputs-1",
        "source": {
            **_dataset_provenance(dataset),
            "archive_member_index": MEMBER_INDEX_NAME,
            "derived_data_license": "CC BY-SA 4.0",
        },
        "primary_case_keys": list(PRIMARY_CASE_KEYS),
        "prespecified_selection": {
            "primary_training_zero_based_indices": list(PRIMARY_INDICES),
            "excluded_prior_training_zero_based_index": 0,
            "excluded_prior_case_id": LEGACY_CASE_ID,
            "primary_slice_selection": PRIMARY_SLICE_SELECTION,
            "protection_challenge_fallback_training_zero_based_indices": list(FALLBACK_INDICES),
            "protection_challenge_min_component_pixels": MIN_PROTECTED_COMPONENT_PIXELS,
            "protection_challenge_min_qualifying_components": 2,
            "protection_challenge_selection": CHALLENGE_SELECTION,
            "control_slice_selection": CONTROL_SELECTION,
        },
        "public_training_order": [
            {"training_entry_zero_based_index": index, "case_id": _case_id(entry), "training_entry": entry}
            for index, entry in enumerate(training[:FALLBACK_INDICES[-1] + 1])
        ],
        "prespecified_comparison": plan,
        "cases": cases,
        "protection_challenge": {
            "status": "selected" if challenge is not None else "unavailable",
            "case_key": challenge["case_key"] if challenge is not None else None,
            "input_dir": challenge["input_dir"] if challenge is not None else None,
            "axial_index_zero_based": challenge["axial_index_zero_based"] if challenge is not None else None,
            "reuses_primary_slice": challenge is not None and challenge["role"] == "primary",
            "searched_cases": searched,
            "interpretation": "按轴位层上的二维 8 连通分量检查保护掩膜，标注分量之间的临床关系未判定。",
        },
        "control": control,
        "reproduction": {
            "working_directory": "RegionAugmentationEngine/code",
            "fetch_and_prepare_command": (
                "OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 python3 -m examples.prepare_msd_colon_cohort "
                "--source-dir /tmp/msd-colon-cohort-raw --output-dir /tmp/msd-colon-cohort-inputs --fetch"
            ),
            "prepare_from_verified_cache": "缓存有配套的原始成员后，同一命令可去掉 --fetch 重建。",
        },
    }
    output_member_index = output_dir / MEMBER_INDEX_NAME
    if output_member_index.resolve() != member_index.resolve():
        output_member_index.write_bytes(member_index.read_bytes())
    _write_json(output_dir / "cohort.json", cohort)
    return cohort


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", required=True, type=Path, help="external cache for verified original archive members")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--fetch", action="store_true", help="fetch missing members by verified tar byte range")
    args = parser.parse_args()
    cohort = prepare(args.source_dir, args.output_dir, fetch=args.fetch)
    print(f"Prepared {len(cohort['primary_case_keys'])} fixed primary slices in {args.output_dir}.")
    print(f"Protection challenge {cohort['protection_challenge']['status']}, control {cohort['control']['material_id']}.")


if __name__ == "__main__":
    main()
