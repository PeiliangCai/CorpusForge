"""Freeze CT-only localization predictions and score independent held-out references."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path
from statistics import median

import numpy as np
from scipy import ndimage
from scipy.optimize import linear_sum_assignment
from scipy.spatial import cKDTree

from .io import InputError, canonical_digest, file_digest, load_json, require_text, write_json
from .localization import (
    STUDY_SCHEMA, load_localization_model, prediction_binding, read_instances, require_sha256,
    source_scope, write_instances,
)
from .materials import read_slice


INPUTS_SCHEMA = "t3-localization-inputs-1"
REFERENCES_SCHEMA = "t3-localization-references-1"
PREDICTIONS_SCHEMA = "t3-localization-predictions-1"
PROTOCOL_SCHEMA = "t3-localization-protocol-1"


@dataclass(frozen=True)
class StudySlice:
    id: str
    source_id: str
    axial_index: int
    image_path: Path
    image_sha256: str
    volume_sha256: str | None


def _load_document(path, schema):
    digest = file_digest(path)
    document = load_json(path)
    if file_digest(path) != digest:
        raise InputError(f"{path}: changed while loading")
    if not isinstance(document, dict) or document.get("schema_version") != schema:
        raise InputError(f"{path}: expected {schema}")
    return document, digest


def load_study_protocol(path):
    document, digest = _load_document(path, PROTOCOL_SCHEMA)
    required = {"cohort", "localization", "augmentation"}
    if any(not isinstance(document.get(key), dict) for key in required):
        raise InputError("localization protocol requires cohort, localization and augmentation sections")
    localization = document["localization"]
    for key in ("one_to_one_minimum_iou", "minimum_positive_case_coverage", "minimum_micro_target_recall",
                "minimum_micro_target_precision", "minimum_matched_pair_median_dice",
                "minimum_negative_slice_specificity", "minimum_valid_prediction_attempt_rate",
                "maximum_matched_pair_median_hd95_mm"):
        value = localization.get(key)
        limit = float("inf") if key == "maximum_matched_pair_median_hd95_mm" else 1
        if type(value) not in (int, float) or not isfinite(value) or not 0 < value <= limit:
            raise InputError(f"localization protocol requires a positive threshold for {key}")
    return document, digest


def _read_study_inputs(path, protocol):
    path = Path(path)
    document, digest = _load_document(path, INPUTS_SCHEMA)
    require_text(document.get("selection_protocol"), "CT-only slice selection protocol")
    rows = document.get("cases")
    if not isinstance(rows, list) or not rows:
        raise InputError("CT-only inputs must contain a nonempty list of axial slices")
    expected_scope = source_scope(protocol["cohort"])
    scans, positions, volumes, seen = [], defaultdict(set), {}, set()
    for row in rows:
        if not isinstance(row, dict) or source_scope(row) != expected_scope:
            raise InputError("all CT-only slices must match the prespecified cohort scope")
        item_id = require_text(row.get("id"), "CT-only slice ID")
        source_id = require_text(row.get("source_id"), "CT-only case ID")
        index = row.get("axial_index")
        if type(index) is not int or index < 0 or index in positions[source_id] or item_id in seen:
            raise InputError("CT-only slices must have unique IDs and unique non-negative axial indices per case")
        image = path.parent / require_text(row.get("image_path"), "CT-only image path")
        image_sha = require_sha256(row.get("image_sha256"), "CT-only image sha256")
        volume_sha = row.get("ct_source_sha256")
        if volume_sha is not None:
            require_sha256(volume_sha, "CT volume sha256")
        if source_id in volumes and volumes[source_id] != volume_sha:
            raise InputError(f"{source_id}: inconsistent source volume fingerprints")
        volumes[source_id] = volume_sha
        scans.append(StudySlice(item_id, source_id, index, image, image_sha, volume_sha))
        positions[source_id].add(index)
        seen.add(item_id)
    expected_case_ids = protocol["cohort"].get("case_ids_in_release_order")
    if not isinstance(expected_case_ids, list) or list(positions) != expected_case_ids:
        raise InputError("CT-only cases differ from the independently prespecified holdout")
    if any(indices != set(range(len(indices))) for indices in positions.values()):
        raise InputError("CT-only cases must contain consecutive complete zero-based axial index lists")
    return scans, digest, document.get("provenance")


def _read_ct(item):
    source = read_slice(item.image_path, allow_unannotated=True)
    if source.labels is not None or source.sha256 != item.image_sha256:
        raise InputError(f"{item.id}: expected the frozen unannotated CT image")
    return source


def freeze_predictions(inputs_path, model_path, protocol_path, out):
    protocol, protocol_digest = load_study_protocol(protocol_path)
    scans, input_digest, _ = _read_study_inputs(inputs_path, protocol)
    model = load_localization_model(model_path)
    if model.identity["scope"] != source_scope(protocol["cohort"]):
        raise InputError("model and prespecified cohort scope differ")
    if {item.source_id for item in scans}.intersection(model.training_source_ids):
        raise InputError("prespecified holdout overlaps model training or selection cases")
    root = Path(out)
    receipt_path = root / "predictions.json"
    if receipt_path.exists():
        raise InputError("a prediction freeze already exists in this output directory")
    rows = []
    for item in scans:
        source = _read_ct(item)
        row = {"id": item.id, "source_id": item.source_id, "source_sha256": source.sha256}
        try:
            labels = model.predict(source)
        except (ValueError, OSError, ArithmeticError, RuntimeError) as error:
            rows.append({**row, "status": "failed", "diagnostic": str(error)})
            continue
        key = canonical_digest(item.id)
        relative = f"labels/{key}.npz"
        write_instances(root / relative, labels)
        rows.append({
            **row, "status": "predicted" if np.any(labels) else "empty",
            "label_artifact": {"path": relative, "sha256": file_digest(root / relative)},
            "binding": prediction_binding(item.id, item.source_id, source, labels, model.identity),
        })
    document = {
        "schema_version": PREDICTIONS_SCHEMA, "phase": "predictions_frozen",
        "completed_at_utc": datetime.now(timezone.utc).isoformat(),
        "input_manifest_sha256": input_digest, "protocol_sha256": protocol_digest,
        "model": model.identity, "training_source_ids": list(model.training_source_ids), "cases": rows,
    }
    write_json(receipt_path, document)
    return receipt_path


def _utc_timestamp(value):
    try:
        timestamp = datetime.fromisoformat(require_text(value, "study phase timestamp"))
    except ValueError as exc:
        raise InputError("study phases require an ISO 8601 UTC timestamp") from exc
    if timestamp.utcoffset() != timezone.utc.utcoffset(timestamp):
        raise InputError("study phases require an ISO 8601 UTC timestamp")
    return timestamp


def _read_receipt(path, scans, input_digest, protocol_digest, scope):
    receipt, digest = _load_document(path, PREDICTIONS_SCHEMA)
    model = receipt.get("model")
    if (receipt.get("phase") != "predictions_frozen" or receipt.get("input_manifest_sha256") != input_digest
            or receipt.get("protocol_sha256") != protocol_digest or not isinstance(model, dict) or model.get("scope") != scope):
        raise InputError("prediction freeze differs from the prespecified cohort, scope or protocol")
    training = receipt.get("training_source_ids")
    if (not isinstance(training, list) or not training or any(not isinstance(item, str) for item in training)
            or {item.source_id for item in scans}.intersection(training)):
        raise InputError("prediction freeze fails holdout independence by case ID")
    rows = receipt.get("cases")
    keys = [(item.id, item.source_id, item.image_sha256) for item in scans]
    if (not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows) or
            [(row.get("id"), row.get("source_id"), row.get("source_sha256")) for row in rows] != keys):
        raise InputError("prediction freeze must cover each CT-only image in manifest order")
    return receipt, digest


def _read_references(path, receipt, receipt_digest, scans):
    path = Path(path)
    references, digest = _load_document(path, REFERENCES_SCHEMA)
    if (references.get("prediction_freeze_sha256") != receipt_digest
            or _utc_timestamp(references.get("released_at_utc")) <= _utc_timestamp(receipt.get("completed_at_utc"))):
        raise InputError("reference disclosure is not bound to a prior prediction freeze")
    rows = references.get("cases")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise InputError("independent reference manifest must contain reference cases")
    by_id = {require_text(row.get("id"), "independent reference slice ID"): row for row in rows}
    if len(by_id) != len(rows) or set(by_id) != {item.id for item in scans}:
        raise InputError("independent reference manifest must cover every frozen CT input")
    files = {}
    for item in scans:
        row = by_id[item.id]
        files[item.id] = (
            path.parent / require_text(row.get("reference_path"), "independent reference path"),
            require_sha256(row.get("reference_sha256"), "independent reference sha256"),
        )
    return files, digest, references.get("provenance")


def _read_prediction(root, row, item, data, model):
    status = row.get("status")
    if status == "failed":
        if "label_artifact" in row or "binding" in row:
            raise InputError("a failed prediction cannot have a label artifact")
        return None
    if status not in ("predicted", "empty"):
        raise InputError("a frozen prediction has no supported inference status")
    record = row.get("label_artifact")
    if not isinstance(record, dict) or set(record) != {"path", "sha256"}:
        raise InputError("a valid prediction requires a frozen label artifact")
    path = (root / require_text(record.get("path"), "prediction label artifact path")).resolve()
    if not path.is_relative_to(root.resolve()):
        raise InputError("prediction label artifact is outside its freeze directory")
    digest = require_sha256(record.get("sha256"), "prediction label artifact sha256")
    labels = read_instances(path, data.image.shape, expected_sha256=digest)
    expected_status = "predicted" if np.any(labels) else "empty"
    if status != expected_status or prediction_binding(item.id, item.source_id, data, labels, model) != row.get("binding"):
        raise InputError(f"{item.id}: frozen prediction label, scope or source fingerprint differs")
    return labels


def instance_ids(labels):
    return [int(value) for value in np.unique(labels) if value != 0]


def _surface_metrics(reference, prediction, spacing):
    ref_points = np.argwhere(reference & ~ndimage.binary_erosion(reference)) * spacing
    pred_points = np.argwhere(prediction & ~ndimage.binary_erosion(prediction)) * spacing
    ref_dist = cKDTree(pred_points).query(ref_points)[0]
    pred_dist = cKDTree(ref_points).query(pred_points)[0]
    return {
        "hd95_mm": max(float(np.percentile(ref_dist, 95)), float(np.percentile(pred_dist, 95))),
        "hausdorff_mm": max(float(ref_dist.max()), float(pred_dist.max())),
        "average_symmetric_surface_distance_mm": float((ref_dist.sum() + pred_dist.sum()) / (len(ref_dist) + len(pred_dist))),
    }


def match_instances(reference, prediction, spacing, threshold):
    refs = instance_ids(reference)
    preds = instance_ids(prediction)
    ref_masks = [reference == label for label in refs]
    pred_masks = [prediction == label for label in preds]
    ref_sizes = [int(mask.sum()) for mask in ref_masks]
    pred_sizes = [int(mask.sum()) for mask in pred_masks]
    overlap = np.array([[int(np.count_nonzero(a & b)) for b in pred_masks] for a in ref_masks], dtype=np.int64)
    assigned = []
    if refs and preds:
        union = np.add.outer(ref_sizes, pred_sizes) - overlap
        iou = overlap / union
        cardinality_weight = min(len(refs), len(preds)) + 1
        weights = np.where(iou >= threshold, cardinality_weight + iou, 0)
        rows, cols = linear_sum_assignment(weights, maximize=True)
        for a, b in zip(rows, cols):
            if weights[a, b] == 0:
                continue
            assigned.append({
                "reference_label": refs[a], "prediction_label": preds[b], "iou": float(iou[a, b]),
                "dice": float(2 * overlap[a, b] / (ref_sizes[a] + pred_sizes[b])),
                "intersection_pixels": int(overlap[a, b]), "union_pixels": int(union[a, b]),
                **_surface_metrics(ref_masks[a], pred_masks[b], spacing),
            })
    assigned_refs = {row["reference_label"]: row for row in assigned}
    assigned_preds = {row["prediction_label"]: row for row in assigned}
    return {
        "matches": assigned,
        "reference_targets": [{"label": label, "pixels": count,
                               "status": "matched" if label in assigned_refs else "missed",
                               "prediction_label": assigned_refs.get(label, {}).get("prediction_label")}
                              for label, count in zip(refs, ref_sizes)],
        "prediction_targets": [{"label": label, "pixels": count,
                                "status": "matched" if label in assigned_preds else "extra",
                                "reference_label": assigned_preds.get(label, {}).get("reference_label")}
                               for label, count in zip(preds, pred_sizes)],
    }


def rate(numerator, denominator):
    return {"numerator": numerator, "denominator": denominator,
            "value": numerator / denominator if denominator else None}


def _summary(rows):
    cases = defaultdict(list)
    for row in rows:
        cases[row["source_id"]].append(row)
    positives = [case for case in cases.values() if any(row["reference_targets"] for row in case)]
    covered = sum(any(row["matches"] for row in case) for case in positives)
    negative = [row for row in rows if not row["reference_targets"]]
    true_negative = sum(row["prediction_status"] == "empty" for row in negative)
    false_positive_slices = sum(bool(row["prediction_targets"]) for row in negative)
    matched = [pair for row in rows for pair in row["matches"]]
    ref_count = sum(len(row["reference_targets"]) for row in rows)
    pred_count = sum(len(row["prediction_targets"]) for row in rows)
    valid_predictions = sum(row["prediction_status"] in ("predicted", "empty") for row in rows)
    contour = {}
    for key in ("iou", "dice", "hd95_mm", "hausdorff_mm", "average_symmetric_surface_distance_mm"):
        values = [pair[key] for pair in matched]
        contour[key] = {"matched_pair_count": len(values), "median": median(values) if values else None,
                        "minimum": min(values) if values else None, "maximum": max(values) if values else None}
    return {
        "cases": len(cases), "slices": len(rows), "positive_slices": len(rows) - len(negative),
        "negative_slices": len(negative), "unmatched_reference_targets": ref_count - len(matched),
        "unmatched_prediction_targets": pred_count - len(matched),
        "valid_prediction_attempt_rate": rate(valid_predictions, len(rows)),
        "positive_case_coverage": rate(covered, len(positives)),
        "target_recall": rate(len(matched), ref_count), "target_precision": rate(len(matched), pred_count),
        "negative_slice_specificity": rate(true_negative, len(negative)),
        "negative_slice_false_positive_rate": rate(false_positive_slices, len(negative)),
        "prediction_status_counts": dict(Counter(row["prediction_status"] for row in rows)),
        "matched_pair_metrics": contour,
    }


def threshold_result(actual, limit, *, maximum=False):
    passed = actual is not None and (actual <= limit if maximum else actual >= limit)
    return {"actual": actual, "maximum" if maximum else "minimum": limit,
            "status": "pass" if passed else "unmeasured" if actual is None else "fail"}


def assess_localization(rows, spec):
    overall = _summary(rows)
    by_case = [{"source_id": source_id, **_summary([row for row in rows if row["source_id"] == source_id])}
               for source_id in dict.fromkeys(row["source_id"] for row in rows)]
    criteria = {
        "positive_case_coverage": threshold_result(overall["positive_case_coverage"]["value"],
                                                  spec["minimum_positive_case_coverage"]),
        "micro_target_recall": threshold_result(overall["target_recall"]["value"], spec["minimum_micro_target_recall"]),
        "micro_target_precision": threshold_result(overall["target_precision"]["value"], spec["minimum_micro_target_precision"]),
        "matched_pair_median_dice": threshold_result(overall["matched_pair_metrics"]["dice"]["median"],
                                                     spec["minimum_matched_pair_median_dice"]),
        "matched_pair_median_hd95_mm": threshold_result(overall["matched_pair_metrics"]["hd95_mm"]["median"],
                                                        spec["maximum_matched_pair_median_hd95_mm"], maximum=True),
        "negative_slice_specificity": threshold_result(overall["negative_slice_specificity"]["value"],
                                                      spec["minimum_negative_slice_specificity"]),
        "valid_prediction_attempt_rate": threshold_result(overall["valid_prediction_attempt_rate"]["value"],
                                                          spec["minimum_valid_prediction_attempt_rate"]),
    }
    failed = [key for key, row in criteria.items() if row["status"] != "pass"]
    gate = {"status": "fail" if failed else "pass", "criteria": criteria, "reasons": failed}
    return {"overall": overall, "by_case": by_case, "slices": rows}, gate


def evaluate_study(inputs_path, predictions_path, references_path, protocol_path, out, *, artifacts_root):
    from .localization_augmentation import assess_augmentation, augment_slice, augmentation_settings

    protocol, protocol_sha = load_study_protocol(protocol_path)
    scans, input_sha, ct_provenance = _read_study_inputs(inputs_path, protocol)
    receipt, predictions_sha = _read_receipt(
        predictions_path, scans, input_sha, protocol_sha, source_scope(protocol["cohort"]),
    )
    references, references_sha, reference_provenance = _read_references(
        references_path, receipt, predictions_sha, scans,
    )
    spec = protocol["augmentation"]
    settings = augmentation_settings(spec)
    rows, augmentation = [], []
    for item, prediction_row in zip(scans, receipt["cases"]):
        source = _read_ct(item)
        predicted_labels = _read_prediction(Path(predictions_path).parent, prediction_row, item, source, receipt["model"])
        reference_path, reference_sha = references[item.id]
        reference_labels = read_instances(reference_path, source.image.shape, expected_sha256=reference_sha)
        correspondence = match_instances(
            reference_labels, predicted_labels if predicted_labels is not None else np.zeros_like(reference_labels),
            source.spacing_mm, protocol["localization"]["one_to_one_minimum_iou"],
        )
        rows.append({
            "id": item.id, "source_id": item.source_id, "axial_index": item.axial_index,
            "source_sha256": source.sha256, "ct_volume_sha256": item.volume_sha256,
            "reference_sha256": reference_sha, "spacing_mm": list(source.spacing_mm),
            "prediction_status": prediction_row["status"], "prediction_artifact": prediction_row.get("label_artifact"),
            "prediction_binding": prediction_row.get("binding"), "prediction_diagnostic": prediction_row.get("diagnostic"),
            **correspondence,
        })
        if item.axial_index % spec["axial_index_stride"] == spec["axial_index_start"]:
            augmentation.append(augment_slice(
                Path(artifacts_root), item, source, reference_labels, predicted_labels, correspondence, spec, settings,
            ))
    localization, loc_gate = assess_localization(rows, protocol["localization"])
    downstream, aug_gate = assess_augmentation(augmentation, spec, cohort_source_ids=protocol["cohort"]["case_ids_in_release_order"])
    output = {
        "schema_version": STUDY_SCHEMA,
        "cohort_kind": "controlled_fixture" if protocol["purpose"] == "controlled_fixture" else "independent_real_ct",
        "protocol_sha256": protocol_sha, "input_manifest_sha256": input_sha,
        "prediction_freeze_sha256": predictions_sha, "reference_manifest_sha256": references_sha,
        "frozen_at_utc": receipt["completed_at_utc"], "model": receipt["model"],
        "training_source_ids": receipt["training_source_ids"], "ct_provenance": ct_provenance,
        "reference_provenance": reference_provenance,
        "integrity": {
            "disjoint_from_model_development": True, "predictions_frozen_before_reference": True,
            "complete_reference_coverage": True,
        },
        "localization": localization, "augmentation": downstream,
        "gates": {"localization": loc_gate, "augmentation": aug_gate},
        "engineering_eligible": loc_gate["status"] == "pass" and aug_gate["status"] == "pass",
        "clinical_validation": "not_established", "formal_dispatch_approval": "not_issued",
    }
    write_json(out, output)
    return Path(out)
