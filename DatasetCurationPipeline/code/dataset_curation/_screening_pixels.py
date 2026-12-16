"""Measure the source and candidate arrays on their original physical grid."""

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import math
from zipfile import BadZipFile

import numpy as np
from scipy import ndimage

from ._screening_input import (
    ScreeningError, artifact, asset_bytes, canonical_digest, is_count, is_digest, is_text, require,
)


_CONNECTIVITY = np.ones((3, 3), dtype=bool)


@dataclass(frozen=True)
class Slice:
    image: np.ndarray
    labels: np.ndarray | None
    spacing: tuple | None
    allowed: np.ndarray | None
    protected: np.ndarray | None


def _boolean_mask(file, name, shape):
    if name not in file:
        return None
    values = file[name]
    require(values.shape == shape and values.dtype.kind in "biu" and np.all((values == 0) | (values == 1)),
            f"{name} must be a binary mask on the source image grid")
    return values.astype(bool, copy=False)


def _labels(values, shape):
    require(values.shape == shape and values.dtype.kind in "iu" and not np.any(values < 0),
            "lesion labels must be nonnegative integers on the corresponding image grid")
    return values


def _slice(record, *, annotated=True):
    try:
        with np.load(BytesIO(asset_bytes(record)), allow_pickle=False) as file:
            require(len(file.files) == len(set(file.files)) and "image" in file, "invalid slice NPZ members")
            image = file["image"]
            require(image.ndim == 2 and min(image.shape) >= 3 and image.dtype.kind in "iuf"
                    and np.isfinite(image).all(), "slice image must be a finite two-dimensional numeric array")
            labels = _labels(file["lesion_labels"], image.shape) if "lesion_labels" in file else None
            require((labels is not None) is annotated, "slice annotation does not match the expected input kind")
            spacing = None
            if "spacing_mm" in file:
                values = file["spacing_mm"]
                require(values.shape == (2,) and values.dtype.kind in "iuf", "invalid row/column pixel spacing")
                spacing = tuple(map(float, values))
                require(all(math.isfinite(value) and value > 0 for value in spacing), "invalid physical pixel spacing")
            return Slice(image, labels, spacing, _boolean_mask(file, "allowed_mask", image.shape),
                         _boolean_mask(file, "protected_mask", image.shape))
    except (OSError, TypeError, ValueError, KeyError, AttributeError, BadZipFile) as error:
        raise ScreeningError(f"{record['path']}: {error}") from error


def _region_masks(record, shape):
    try:
        with np.load(BytesIO(asset_bytes(record)), allow_pickle=False) as file:
            require(sorted(file.files) == ["allowed_mask", "protected_mask"], "missing or unexpected region mask")
            return _boolean_mask(file, "allowed_mask", shape), _boolean_mask(file, "protected_mask", shape)
    except (OSError, TypeError, ValueError, KeyError, AttributeError, BadZipFile) as error:
        raise ScreeningError(f"{record['path']}: {error}") from error


def array_digest(*arrays):
    content = sha256()
    for array in arrays:
        content.update(array.dtype.str.encode())
        content.update(str(array.shape).encode())
        content.update(np.ascontiguousarray(array).tobytes())
    return content.hexdigest()


def _measure(mask, spacing):
    """Find the furthest two contour pixel centers in row/column millimetres."""
    contour = np.argwhere(mask & ~ndimage.binary_erosion(mask))
    longest, endpoints = -1.0, None
    for start in range(0, len(contour), 256):
        delta = contour[start:start + 256, None] - contour[None, :]
        distances = np.hypot(delta[:, :, 0] * spacing[0], delta[:, :, 1] * spacing[1])
        row, col = np.unravel_index(np.argmax(distances), distances.shape)
        if distances[row, col] > longest:
            longest = float(distances[row, col])
            endpoints = contour[[start + row, col]].tolist()
    require(math.isfinite(longest) and endpoints is not None, "diameter is outside the supported physical scale")
    return longest, endpoints


def _expected_regions(source, target, other, margin):
    width = 2 * min(margin, max(target.shape)) + 1
    allowed = ndimage.maximum_filter1d(target, size=width, axis=0, mode="constant")
    allowed = ndimage.maximum_filter1d(allowed, size=width, axis=1, mode="constant")
    if source.allowed is not None:
        allowed &= source.allowed
    protected = other.copy()
    if source.protected is not None:
        protected |= source.protected
    return allowed & ~protected, protected


def _automatic_localization(source, original, assets, manifest, row, root):
    evidence = original.get("localization")
    require(isinstance(evidence, dict) and evidence.get("status") == "localized"
            and evidence.get("material_id") == row["material_id"], "automatic localization has no bound prediction")
    reference = [entry for entry in manifest.get("automatic_localization", [])
                 if entry.get("material_id") == row["material_id"]]
    require(len(reference) == 1 and all(evidence.get(key) == value for key, value in reference[0].items()),
            "automatic localization differs from the round localization record")
    assets["original_raw_slice"] = artifact(root, evidence.get("raw_slice"), "automatic localization raw slice")
    assets["localization_labels"] = artifact(root, evidence.get("label_artifact"), "automatic localization label artifact")
    raw = _slice(assets["original_raw_slice"], annotated=False)
    prediction = assets["localization_labels"]
    try:
        with np.load(BytesIO(asset_bytes(prediction)), allow_pickle=False) as file:
            require(file.files == ["lesion_labels"], "automatic localization artifact must contain only the labels")
            labels = _labels(file["lesion_labels"], raw.image.shape)
    except (OSError, TypeError, ValueError, KeyError, AttributeError, BadZipFile) as error:
        raise ScreeningError(f"{prediction['path']}: {error}") from error
    model = evidence.get("model")
    purpose = "dispatch" if not manifest["engineering_only"] else manifest["rule_purpose"]
    require(isinstance(model, dict) and isinstance(model.get("scope"), dict) and is_text(evidence.get("source_id"))
            and evidence.get("purpose") == purpose and raw.spacing is not None
            and is_text(evidence.get("review_record_ref"))
            and all(is_digest(evidence.get(key)) for key in ("approval_sha256", "evaluation_sha256")),
            "automatic localization has no reviewed model scope or approval binding")
    binding = {
        "material_id": row["material_id"], "source_id": evidence["source_id"],
        "source_sha256": assets["original_raw_slice"]["sha256"], "grid_shape_rc": list(raw.image.shape),
        "spacing_mm": list(raw.spacing), "lesion_labels_sha256": array_digest(labels), "model": model,
    }
    prediction_sha = canonical_digest(binding)
    require(all(evidence.get(key) == value for key, value in binding.items())
            and evidence.get("prediction_sha256") == prediction_sha
            and evidence.get("image_ref") == f"t3-ct://slice/{binding['source_sha256']}"
            and evidence.get("annotation_ref") == f"t3-automatic://prediction/{prediction_sha}"
            and raw.spacing == source.spacing and raw.image.dtype == source.image.dtype
            and labels.dtype == source.labels.dtype and np.array_equal(labels, source.labels)
            and np.array_equal(raw.image, source.image) and np.array_equal(raw.allowed, source.allowed)
            and np.array_equal(raw.protected, source.protected),
            "automatic localization evidence does not reproduce the archived source pixels and labels")
    return evidence


def inspect_pixels(root, manifest, row, margin):
    original, candidate, lesion = row["original"], row["candidate"], row["lesion"]
    assets = {
        "original_slice": artifact(root, original.get("slice"), "original slice"),
        "candidate_slice": artifact(root, candidate.get("slice"), "candidate slice"),
        "original_overlay": artifact(root, original.get("overlay"), "original overlay"),
        "candidate_overlay": artifact(root, candidate.get("overlay"), "candidate overlay"),
        "region_masks": artifact(root, row.get("allowed_region"), "region masks"),
    }
    require(original.get("sha256") == assets["original_slice"]["sha256"], "archived source digests disagree")
    source, result = _slice(assets["original_slice"]), _slice(assets["candidate_slice"])
    asset_bytes(assets["original_overlay"])
    asset_bytes(assets["candidate_overlay"])
    allowed, protected = _region_masks(assets["region_masks"], source.image.shape)
    require(array_digest(result.image, result.labels) == candidate.get("content_sha256"),
            "candidate array content digest differs from the T3 manifest")
    automatic = None
    if original.get("material_kind") == "unannotated_axial_ct":
        automatic = _automatic_localization(source, original, assets, manifest, row, root)
    else:
        require(original.get("localization") is None, "annotated material contains an unrelated localization binding")
    original_spacing = list(source.spacing) if source.spacing is not None else None
    source_label, candidate_label = lesion.get("source_label"), lesion.get("candidate_label")
    require(is_count(source_label) and source_label > 0 and is_count(candidate_label) and candidate_label > 0,
            "source and candidate lesion labels must be positive integers")
    facts = {
        "measurement_scope": "single_axial_slice", "spacing_mm": original_spacing, "physical_spacing_verified": False,
        "source_diameter_mm": None, "candidate_diameter_mm": None, "diameter_delta_mm": None,
        "source_area_mm2": None, "candidate_area_mm2": None, "same_lesion": False,
        "source_label": source_label, "candidate_label": candidate_label, "automatic_localization": automatic,
        "grid_shape_rc": list(source.image.shape),
    }
    if (source.image.shape != result.image.shape or source.image.dtype != result.image.dtype
            or source.labels.dtype != result.labels.dtype):
        return assets, facts, ["candidate_grid_differs_from_source"], []
    excluded, pending = [], []
    if source.spacing != result.spacing or lesion.get("spacing_mm") != original_spacing:
        excluded.append("pixel_spacing_differs_from_source")
    else:
        facts["physical_spacing_verified"] = source.spacing is not None
    old_target, new_target = source.labels == source_label, result.labels == candidate_label
    old_other = np.where(old_target, 0, source.labels)
    new_other = np.where(new_target, 0, result.labels)
    expected_allowed, expected_protected = _expected_regions(source, old_target, old_other != 0, margin)
    region_match = np.array_equal(allowed, expected_allowed) and np.array_equal(protected, expected_protected)
    if not region_match:
        excluded.append("region_masks_disagree_with_source_annotation")
    image_delta = source.image != result.image
    mask_delta = old_target != new_target
    union = old_target | new_target
    for name, mask in (("target_union_bounds_rc", union), ("candidate_target_bounds_rc", new_target)):
        if mask.any():
            coordinates = np.argwhere(mask)
            facts[name] = [coordinates.min(axis=0).tolist(), coordinates.max(axis=0).tolist()]
    facts.update({
        "region_masks_match": region_match,
        "source_area_pixels": int(old_target.sum()), "candidate_area_pixels": int(new_target.sum()),
        "shared_target_pixels": int(np.count_nonzero(old_target & new_target)),
        "other_lesion_count": int(np.unique(old_other[old_other != 0]).size),
        "other_lesion_label_mismatch_pixels": int(np.count_nonzero(old_other != new_other)),
        "other_lesion_changed_image_pixels": int(np.count_nonzero(image_delta & (old_other != 0))),
        "changed_target_mask_pixels": int(np.count_nonzero(mask_delta)),
        "changed_image_pixels": int(np.count_nonzero(image_delta)),
        "changed_target_image_pixels": int(np.count_nonzero(image_delta & union)),
        "changed_permitted_neighbor_pixels": int(np.count_nonzero(image_delta & expected_allowed & ~union)),
        "outside_allowed_image_pixels": int(np.count_nonzero(image_delta & ~expected_allowed)),
        "outside_allowed_mask_pixels": int(np.count_nonzero(mask_delta & ~expected_allowed)),
        "protected_image_pixels": int(np.count_nonzero(image_delta & expected_protected)),
        "target_overlap_protected_pixels": int(np.count_nonzero(new_target & expected_protected)),
    })
    facts["unchanged_image"] = facts["changed_image_pixels"] == 0
    if facts["unchanged_image"]:
        excluded.append("unchanged_image")
    other_changed = facts["other_lesion_label_mismatch_pixels"] or facts["other_lesion_changed_image_pixels"]
    if other_changed:
        excluded.append("other_lesion_changed")
    if facts["outside_allowed_image_pixels"] or facts["outside_allowed_mask_pixels"]:
        excluded.append("outside_allowed_region")
    if facts["protected_image_pixels"] or facts["target_overlap_protected_pixels"]:
        excluded.append("protected_region_changed")
    if np.any(old_target & ~expected_allowed):
        excluded.append("target_partly_outside_permitted_source_region")
    source_count = ndimage.label(old_target, structure=_CONNECTIVITY)[1]
    candidate_count = ndimage.label(new_target, structure=_CONNECTIVITY)[1]
    facts["source_target_components"], facts["candidate_target_components"] = source_count, candidate_count
    if source_count != 1:
        pending.append("source_lesion_annotation_missing_or_ambiguous")
    elif candidate_count != 1:
        excluded.append("candidate_target_missing_or_disconnected")
    elif (source_label != candidate_label or not facts["shared_target_pixels"] or other_changed
          or (not facts["unchanged_image"] and not facts["changed_target_image_pixels"])):
        excluded.append("same_lesion_correspondence_failed")
    else:
        facts["same_lesion"] = True
    if facts["physical_spacing_verified"] and source_count == candidate_count == 1:
        old_mm, old_ends = _measure(old_target, source.spacing)
        new_mm, new_ends = _measure(new_target, source.spacing)
        pixel_area = math.prod(source.spacing)
        source_area, candidate_area = facts["source_area_pixels"] * pixel_area, facts["candidate_area_pixels"] * pixel_area
        require(math.isfinite(source_area) and math.isfinite(candidate_area), "area is outside the supported physical scale")
        facts.update({
            "source_diameter_mm": old_mm, "candidate_diameter_mm": new_mm, "diameter_delta_mm": new_mm - old_mm,
            "source_diameter_endpoints_rc": old_ends, "candidate_diameter_endpoints_rc": new_ends,
            "source_area_mm2": source_area, "candidate_area_mm2": candidate_area,
        })
    return assets, facts, excluded, pending
