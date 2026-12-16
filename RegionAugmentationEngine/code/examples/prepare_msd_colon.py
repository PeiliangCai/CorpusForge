"""Prepare the fixed MSD colon_219 engineering example from the code directory.

Run `python -m examples.prepare_msd_colon --source-dir /tmp/msd-colon-219 --fetch`
with the runtime requirements and optional nibabel installed. With the three
source files already present, omit `--fetch` to run entirely offline.
"""

from __future__ import annotations

import argparse
from hashlib import file_digest, sha256
import json
import math
from pathlib import Path
from urllib.request import Request, urlopen

import nibabel as nib
import numpy as np
from scipy import ndimage

from examples.audit_msd_colon import measure_diameter
from region_augmentation.geometry import long_diameter_mm


CASE_ID = "colon_219"
DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "evidence" / "msd-colon-219" / "input"
PRIMARY_SLICE_SELECTION = "比较所有轴位层的正标注面积，取最大值，平局取 RAS 体素层索引较低者。选中层内取最大 8 连通分量，平局取输出行优先扫描较早者。"
ARCHIVE = {
    "url": "https://msd-for-monai.s3.us-west-2.amazonaws.com/Task10_Colon.tar",
    "etag": '"6b639adce21b4e4fffc3b61ee5682559-745"',
    "size_bytes": 6_242_760_704,
    "members": {
        "dataset": {
            "local_name": "dataset.json",
            "member_name": "Task10_Colon/dataset.json",
            "inclusive_byte_range": [7_680, 19_804],
            "sha256": "bd77b3c4c07e149b194f9ea969c7ba07a13cbaecd483b2bbb72b185799e3ff54",
        },
        "image": {
            "local_name": "image-colon_219.nii.gz",
            "member_name": "Task10_Colon/imagesTr/colon_219.nii.gz",
            "inclusive_byte_range": [2_033_945_088, 2_074_278_891],
            "sha256": "d323c02bfdf96c0e26495db63e3f804a364def7cdd1946be6a2369dd3a4bd7d1",
        },
        "label": {
            "local_name": "label-colon_219.nii.gz",
            "member_name": "Task10_Colon/labelsTr/colon_219.nii.gz",
            "inclusive_byte_range": [6_228_508_672, 6_228_657_438],
            "sha256": "bde7ef2a6d41949f01b855cbcc3867509d74f67ea51f8bbdc4873b7a1e9a7f4c",
        },
    },
}


def _archive_member(source_dir, name, fetch):
    member = ARCHIVE["members"][name]
    path = source_dir / member["local_name"]
    start, end = member["inclusive_byte_range"]
    size = end - start + 1
    if path.is_file():
        with path.open("rb") as source:
            if file_digest(source, "sha256").hexdigest() != member["sha256"]:
                raise ValueError(f"unexpected SHA-256 for {path}")
        return path
    if not fetch:
        raise FileNotFoundError(f"missing {path}; supply the verified file or use --fetch")
    # The query identifies the requested range even through intermediaries caching responses.
    request = Request(
        f"{ARCHIVE['url']}?corpusforge_range={start}-{end}",
        headers={"Range": f"bytes={start}-{end}", "If-Match": ARCHIVE["etag"]},
    )
    with urlopen(request, timeout=60) as response:
        expected = f"bytes {start}-{end}/{ARCHIVE['size_bytes']}"
        if response.status != 206 or response.headers.get("Content-Range") != expected:
            raise ValueError(f"archive server did not return the requested range for {name}")
        data = response.read(size + 1)
    if len(data) != size or sha256(data).hexdigest() != member["sha256"]:
        raise ValueError(f"unexpected content for archive member {name}")
    source_dir.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _canonical_volume(volume):
    if volume.ndim != 3:
        raise ValueError("NIfTI must contain a three-dimensional voxel grid")
    if volume.header.get_xyzt_units()[0] != "mm":
        raise ValueError("NIfTI units must explicitly identify millimeters")
    if not np.isfinite(volume.affine).all():
        raise ValueError("NIfTI affine must contain finite values")
    qform, qcode = volume.get_qform(coded=True)
    sform, scode = volume.get_sform(coded=True)
    if not (qcode or scode):
        raise ValueError("NIfTI must contain an explicit qform or sform")
    if qcode and scode and not np.allclose(qform, sform, rtol=0, atol=1e-5):
        raise ValueError("NIfTI qform and sform disagree")
    canonical = nib.as_closest_canonical(volume, enforce_diag=True)
    if nib.aff2axcodes(canonical.affine) != ("R", "A", "S"):
        raise ValueError("NIfTI must align to axial RAS axes by reorientation alone")
    return canonical


def _canonical_pair(image_path, label_path):
    image, label = nib.load(image_path), nib.load(label_path)
    if image.ndim != 3 or image.shape != label.shape:
        raise ValueError("CT and label must share one three-dimensional voxel grid")
    if not np.allclose(image.affine, label.affine, rtol=0, atol=1e-5):
        raise ValueError("CT and label voxel-to-RAS transforms disagree")
    canonical_image, canonical_label = _canonical_volume(image), _canonical_volume(label)
    if canonical_image.shape != canonical_label.shape or not np.allclose(
        canonical_image.affine, canonical_label.affine, rtol=0, atol=1e-5,
    ):
        raise ValueError("canonical CT and label grids disagree")
    return image, label, canonical_image, canonical_label


def _label_planes(label):
    data = np.asanyarray(label.dataobj)
    if not np.all((data == 0) | (data == 1)):
        raise ValueError("MSD source labels must encode background 0 and the colon tumor as 1")
    return data, np.count_nonzero(data, axis=(0, 1))


def _primary_index(counts):
    selected = int(counts.argmax())
    if not counts[selected]:
        raise ValueError("MSD label contains no tumor")
    return selected


def _display_plane(array):
    # Radiological display has anterior at the top and patient right at the left.
    return np.asanyarray(array).T[::-1, ::-1]


def _display_ct(image, selected):
    ct = np.ascontiguousarray(_display_plane(image.dataobj[:, :, selected]))
    if not np.isfinite(ct).all():
        raise ValueError("CT slice contains nonfinite intensities")
    return ct


def _label_components(plane):
    components, _ = ndimage.label(_display_plane(plane), structure=np.ones((3, 3), dtype=bool))
    areas = np.bincount(components.ravel())[1:]
    return components, areas


def _slice_at(image, data, counts, selected):
    ct = _display_ct(image, selected)
    components, areas = _label_components(data[:, :, selected])
    count = len(areas)
    target = int(areas.argmax()) + 1
    order = [target] + [component for component in range(1, count + 1) if component != target]
    lookup = np.zeros(count + 1, dtype=np.int32)
    lookup[order] = np.arange(1, count + 1)
    labels = lookup[components]
    return ct, labels, selected, counts, [int(areas[component - 1]) for component in order]


def _slice_arrays(image, label):
    data, counts = _label_planes(label)
    return _slice_at(image, data, counts, _primary_index(counts))


def _write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _display_geometry(volumes, shape):
    original_image, _, canonical_image, _ = volumes
    spacing = nib.affines.voxel_sizes(canonical_image.affine)[[1, 0]]
    height, width = shape
    canonical_from_display = np.array([
        [0, -1, 0, width - 1],
        [-1, 0, 0, height - 1],
        [0, 0, 1, 0],
        [0, 0, 0, 1],
    ])
    ras_from_display = canonical_image.affine @ canonical_from_display
    original_from_canonical = nib.orientations.inv_ornt_aff(
        nib.orientations.io_orientation(original_image.affine), original_image.shape,
    )
    original_from_display = original_from_canonical @ canonical_from_display
    return spacing, ras_from_display, original_from_display


def _slice_geometry(volumes, image, spacing, ras_from_display, original_from_display, axial_position):
    original_image, original_label, canonical_image, _ = volumes
    return {
        "source_shape_ijk": original_image.shape,
        "shape_rc": image.shape,
        "nifti_xyz_unit": original_image.header.get_xyzt_units()[0],
        "original_axis_codes_ijk": nib.aff2axcodes(original_image.affine),
        "canonical_axis_codes_ijk": nib.aff2axcodes(canonical_image.affine),
        "display_axis_codes_rck": nib.aff2axcodes(ras_from_display),
        "source_spacing_mm_ijk": nib.affines.voxel_sizes(original_image.affine).tolist(),
        "spacing_mm_rc": spacing.tolist(),
        "source_image_voxel_to_ras_mm": original_image.affine.tolist(),
        "source_label_voxel_to_ras_mm": original_label.affine.tolist(),
        "source_affine_max_abs_difference": float(np.max(np.abs(original_image.affine - original_label.affine))),
        "source_transform_codes_qform_sform": {
            name: [int(volume.header[code]) for code in ("qform_code", "sform_code")]
            for name, volume in (("image", original_image), ("label", original_label))
        },
        "canonical_voxel_to_ras_mm": canonical_image.affine.tolist(),
        "display_rck_to_original_ijk": original_from_display.tolist(),
        "display_rck_to_ras_mm": ras_from_display.tolist(),
        "axial_position_ras_s_mm": float(axial_position),
        "image_dtype": image.dtype.name,
        "source_image_nifti_scaling": [float(original_image.dataobj.slope), float(original_image.dataobj.inter)],
        "image_intensity_range": [float(image.min()), float(image.max())],
    }


def _write_slice(output_dir, image, labels, spacing, *, protected=None):
    output_dir.mkdir(parents=True, exist_ok=True)
    arrays = {"image": image, "lesion_labels": labels, "spacing_mm": spacing}
    if protected is not None:
        arrays["protected_mask"] = protected
    path = output_dir / "slice.npz"
    np.savez_compressed(path, **arrays)
    with path.open("rb") as source:
        return path, file_digest(source, "sha256").hexdigest()


def _dataset_provenance(dataset):
    return {
        "dataset": "Medical Segmentation Decathlon, Task10_Colon",
        "provider": dataset["reference"].strip(),
        "official_release": dataset["release"],
        "official_registry": "https://registry.opendata.aws/msd/",
        "citation": "Antonelli et al. The Medical Segmentation Decathlon. Nature Communications 13, 4128 (2022).",
        "citation_url": "https://doi.org/10.1038/s41467-022-30695-9",
        "license": "CC BY-SA 4.0",
        "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
    }


def _write_positive_input(output_dir, dataset, volumes, arrays, archive, *,
                          case_id, case_key, training_index, selection=PRIMARY_SLICE_SELECTION, eligible=None):
    legacy = case_key == CASE_ID
    image, labels, selected, counts, component_sizes = arrays
    spacing, ras_from_display, original_from_display = _display_geometry(volumes, image.shape)
    target = labels == 1
    baseline = long_diameter_mm(target, spacing)
    independent, endpoints, contour_pixels = measure_diameter(target, np.diag(spacing))
    endpoints_rck = np.column_stack((endpoints, np.full(2, selected)))
    endpoints_world = nib.affines.apply_affine(ras_from_display, endpoints_rck)
    world_distance = math.dist(*endpoints_world)
    if any(not math.isclose(baseline, value, rel_tol=0, abs_tol=1e-9) for value in (independent, world_distance)):
        raise ValueError("production, independent pixel-center and world-space diameter checks disagree")
    interval = [baseline + 0.5, baseline + 2.0]

    slice_path, slice_hash = _write_slice(
        output_dir, image, labels, spacing, protected=labels > 1 if len(component_sizes) > 1 else None,
    )

    material_id = f"{case_key}-axial-{selected}"
    lesions = [{
        "id": f"{case_key}-lesion-{label}",
        "label": label,
        "findings": {"example-size": {
            "status": "present" if label == 1 else "unverified",
            "basis": (
                "MSD Task10_Colon 训练标注中的结肠原发肿瘤轮廓" if legacy else
                "MSD Task10_Colon 训练标注在该轴位切片上的最大二维 8 连通分量"
            ) if label == 1 else "该切片的其他标注分量，已保护",
        }},
    } for label in range(1, len(component_sizes) + 1)]
    _write_json(output_dir / "materials.json", {
        "schema_version": "t3-materials-1",
        "materials": [{
            "id": material_id,
            "slice": slice_path.name,
            "material_kind": "annotated_axial_ct",
            "scope": "single_axial_slice",
            "modality": "CT",
            "provenance": "source.json",
            "annotation_source": "MSD Task10_Colon",
            "lesions": lesions,
        }],
    })
    _write_json(output_dir / "rules.json", {
        "schema_version": "t3-example-rules-1",
        "task_id": f"msd-{case_key.replace('_', '-')}-single-slice",
        "target_count": 1,
        "candidate_limit": 9,
        "tendencies": [{
            "id": "example-size",
            "original_text": "在同一轴位 CT 切片上生成原标注病灶长径落在示例区间内的局部变体。",
            "source": {"kind": "engineering_example", "reference": (
                "按 T3 首例预设的基线增量区间，非临床任务规则" if legacy else
                "T3 多病例工程对照以同层目标分量原样长径加 0.5–2.0 mm 固定闭区间"
            )},
            "interval_mm": interval,
        }],
    })
    tied_indices = np.flatnonzero(counts == counts[selected]).tolist()
    if eligible is not None:
        tied_indices = [index for index in tied_indices if index in eligible]
    provenance = {
        **_dataset_provenance(dataset),
        "modifications": "从同网格体数据抽取一个轴位平面，CT 和标注同步转置及翻转。CT 保留输入强度精度。原二值分割转为连通分量编号，目标为 1。该切片派生数据沿用 CC BY-SA 4.0。",
        "archive": archive,
        "case_id": case_id,
        "case_number": int(case_id.removeprefix("colon_")),
        "training_entry_zero_based_index": training_index,
        "training_entry": dataset["training"][training_index],
        "slice": {
            "path": slice_path.name,
            "sha256": slice_hash,
            "selection": selection,
            "axial_index_zero_based": selected,
            "maximum_area_tied_indices_zero_based": tied_indices,
            "annotated_pixels": int(counts[selected]),
            "annotated_area_mm2": float(counts[selected] * np.prod(spacing)),
            "component_sizes_in_label_order": component_sizes,
            "target_label": 1,
            "protected_labels": list(range(2, len(component_sizes) + 1)),
            **_slice_geometry(volumes, image, spacing, ras_from_display, original_from_display, endpoints_world[0, 2]),
        },
        "baseline_measurement": {
            "definition": "同一标注病灶二维外轮廓上任意两前景像素中心的最大欧氏距离，行列分别按毫米间距换算。",
            "diameter_mm": baseline,
            "independent_method": "提取四邻域像素轮廓，穷举所有点对后以实际 RAS 毫米坐标复核最长点对。",
            "independent_diameter_mm": independent,
            "endpoint_world_distance_mm": world_distance,
            "contour_pixels": contour_pixels,
            "endpoints_rc": endpoints.tolist(),
            "endpoints_original_ijk": nib.affines.apply_affine(original_from_display, endpoints_rck).astype(int).tolist(),
            "endpoints_ras_mm": endpoints_world.tolist(),
        },
        "prespecified_comparison": {
            "purpose": (
                "真实单片工程例，区间和搜索参数作方法对照使用。" if legacy else
                "固定真实病例轴位层的三法工程对照。区间和搜索参数在运行搜索前设定。"
            ),
            "closed_interval_mm": interval,
            "interval_from_baseline_increment_mm": [0.5, 2.0],
            "methods": ["mhoa", "mscea", "hybrid"],
            "includes_identity_control": True,
            "evaluations_per_method_seed": 60,
            "population_size": 10,
            "top_k_per_method_seed": 1,
            "seeds": [11, 23, 37],
            "n_controls": 8,
            "max_displacement_px_per_axis": 3,
            "margin_px": 6,
            "mscea_hybrid_initial_radius_px": 1,
            "mscea_hybrid_alpha": 1 / 512,
            "alpha_normalization_canvas_px_rc": [512, 512],
            "alpha_reason": (
                "论文 α=0.07 在 512 像素轴上产生约 35 像素初始半径，超出每轴 3 像素的 T3 硬界。首例将初始半径设为 1 像素以保留自适应扩展空间。"
                if legacy else "沿用首例预设 α=1/512，512×512 输入的两轴初始半径均为 1 像素，每轴硬界为 3 像素。"
            ),
            "numeric_threads": {"OPENBLAS_NUM_THREADS": 1, "OMP_NUM_THREADS": 1},
        },
    }
    if not legacy:
        provenance["case_key"] = case_key
    _write_json(output_dir / "source.json", provenance)
    return material_id, baseline, interval


def prepare(source_dir, output_dir, *, fetch=False):
    paths = {name: _archive_member(source_dir, name, fetch) for name in ARCHIVE["members"]}
    dataset = json.loads(paths["dataset"].read_text(encoding="utf-8"))
    if dataset["training"][0] != {"image": "./imagesTr/colon_219.nii.gz", "label": "./labelsTr/colon_219.nii.gz"}:
        raise ValueError("verified source does not list the selected case first")
    volumes = _canonical_pair(paths["image"], paths["label"])
    return _write_positive_input(
        output_dir, dataset, volumes, _slice_arrays(*volumes[2:]), ARCHIVE,
        case_id=CASE_ID, case_key=CASE_ID, training_index=0,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", required=True, type=Path, help="cache for the three original archive members")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--fetch", action="store_true", help="fetch missing members by verified byte range")
    args = parser.parse_args()
    material_id, baseline, interval = prepare(args.source_dir, args.output_dir, fetch=args.fetch)
    print(f"{material_id} prepared in {args.output_dir}. Baseline {baseline:.8f} mm, interval {interval}.")


if __name__ == "__main__":
    main()
