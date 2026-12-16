"""Read two-dimensional CT slices, supplied annotations and source observations."""

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
from zipfile import BadZipFile

import numpy as np

from .io import InputError, canonical_digest, load_json, require_text


MATERIAL_SCHEMA = "t3-materials-1"
UNANNOTATED_KIND = "unannotated_axial_ct"
CT_AXIAL_SCOPE = re.compile(r"(?:single[-_ ]axial[-_ ]slice|axial[-_ ]slice|"
                            r"(?:单张|单幅|单个|单)?轴位(?:\s*CT\s*)?(?:切片|图像|层面)|轴位单(?:切片|层面))", re.I)
_LOCALIZATION_DISPATCH_FIELDS = {
    "approvalSha256": "approval_sha256", "evaluationSha256": "evaluation_sha256",
    "predictionSha256": "prediction_sha256", "reviewRecordRef": "review_record_ref",
}


@dataclass(frozen=True)
class SliceData:
    image: np.ndarray
    labels: np.ndarray | None
    spacing_mm: tuple | None
    allowed: np.ndarray | None
    protected: np.ndarray | None
    sha256: str


@dataclass(frozen=True)
class Lesion:
    id: str
    label: int
    findings: dict


@dataclass(frozen=True)
class Material:
    id: str
    data: SliceData
    record: dict
    lesions: tuple
    provenance: dict | str | None
    localization: dict | None = None


def _optional_mask(file, field, shape):
    if field not in file:
        return None
    value = file[field]
    if value.shape != shape or value.dtype.kind not in "biu" or not np.all((value == 0) | (value == 1)):
        raise InputError(f"{field} must be a binary array on the image grid")
    return value.astype(bool)


def read_slice(path, *, allow_unannotated=False, allow_missing_spacing=False):
    try:
        raw = Path(path).read_bytes()
        with np.load(BytesIO(raw), allow_pickle=False) as file:
            required = {"image"}
            if not allow_missing_spacing:
                required.add("spacing_mm")
            if not allow_unannotated:
                required.add("lesion_labels")
            if not required <= set(file.files) or len(file.files) != len(set(file.files)):
                raise InputError(f"NPZ requires {', '.join(sorted(required))} with row/column spacing in spacing_mm")
            image = file["image"]
            labels = file["lesion_labels"] if "lesion_labels" in file else None
            if image.ndim != 2 or min(image.shape) < 3 or image.dtype.kind not in "iuf" or not np.isfinite(image).all():
                raise InputError("image must be a finite real two-dimensional slice")
            if labels is not None and (labels.shape != image.shape or labels.dtype.kind not in "iu" or np.any(labels < 0)):
                raise InputError("lesion_labels must use non-negative integers on the image grid, with zero as background")
            spacing_mm = None
            if "spacing_mm" in file:
                spacing = file["spacing_mm"]
                if (spacing.shape != (2,) or spacing.dtype.kind not in "iuf"
                        or not np.isfinite(spacing).all() or np.any(spacing <= 0)):
                    raise InputError("spacing_mm requires two finite positive values in [row, column] order")
                spacing_mm = tuple(float(value) for value in spacing)
                if not np.isfinite(spacing_mm).all() or min(spacing_mm) <= 0:
                    raise InputError("spacing_mm values are outside the supported numeric range")
            allowed = _optional_mask(file, "allowed_mask", image.shape)
            protected = _optional_mask(file, "protected_mask", image.shape)
    except (OSError, TypeError, ValueError, AttributeError, BadZipFile) as error:
        raise InputError(f"{path}: {error}") from error
    return SliceData(image, labels, spacing_mm, allowed, protected, sha256(raw).hexdigest())


def _finding_observations(observations):
    if not isinstance(observations, dict):
        raise InputError("lesion findings must be keyed by tendency ID")
    for tendency_id, entry in observations.items():
        require_text(tendency_id, "finding tendency ID")
        if not isinstance(entry, dict) or entry.get("status") not in ("present", "absent", "unverified"):
            raise InputError("source finding status must be present, absent or unverified")
        require_text(entry.get("basis"), "source finding observation basis")
    return observations


def _material(record, path, *, allow_missing_spacing=False):
    if not isinstance(record, dict):
        raise InputError("each material record must be a JSON object")
    fields = {"id", "slice", "material_kind", "scope", "modality", "lesions", "original_description", "provenance",
              "annotation_source", "t2_reference", "display_window", "dataset", "cancer_type", "source_id"}
    if set(record) - fields:
        raise InputError(f"unsupported material fields: {', '.join(sorted(set(record) - fields))}")
    material_id = require_text(record.get("id"), "material id")
    slice_ref = require_text(record.get("slice"), f"{material_id} slice path")
    kind = record.get("material_kind")
    if kind not in ("synthetic", "annotated_axial_ct", UNANNOTATED_KIND):
        raise InputError(f"{material_id}: unsupported material_kind")
    require_text(record.get("scope"), f"{material_id} scope")
    require_text(record.get("modality"), f"{material_id} modality")
    display = record.get("display_window")
    if display is not None and (not isinstance(display, list) or len(display) != 2
                                or any(type(value) not in (int, float) or not np.isfinite(value) for value in display)
                                or display[0] >= display[1]):
        raise InputError(f"{material_id}: display_window must be an increasing pair of finite intensity values")
    t2_ref = record.get("t2_reference")
    if t2_ref is not None:
        if not isinstance(t2_ref, dict):
            raise InputError(f"{material_id}: t2_reference must be an object")
        for field in ("image_ref", "annotation_ref", "cancer_type"):
            require_text(t2_ref.get(field), f"{material_id} {field}")
    provenance = record.get("provenance")
    if isinstance(provenance, str) and "://" not in provenance and Path(provenance).suffix.lower() == ".json":
        provenance = load_json(path.parent / provenance)
        if not isinstance(provenance, dict):
            raise InputError(f"{material_id}: provenance file must be a JSON object")
    if provenance is not None and not isinstance(provenance, (dict, str)):
        raise InputError(f"{material_id}: provenance must be an object, external reference or JSON filename")
    if kind == UNANNOTATED_KIND:
        if record.get("lesions") not in (None, []) or record.get("annotation_source") is not None:
            raise InputError(f"{material_id}: unannotated materials cannot supply lesion observations or annotation provenance")
        data = read_slice(path.parent / slice_ref, allow_unannotated=True, allow_missing_spacing=allow_missing_spacing)
        if data.labels is not None:
            raise InputError(f"{material_id}: an unannotated slice must omit lesion_labels")
        return Material(material_id, data, record, (), provenance)
    records = record.get("lesions")
    if not isinstance(records, list):
        raise InputError(f"{material_id}: lesions must be a list of labeled findings")
    data = read_slice(path.parent / slice_ref, allow_missing_spacing=allow_missing_spacing)
    lesions = []
    labels = set()
    ids = set()
    for row in records:
        if not isinstance(row, dict) or set(row) != {"id", "label", "findings"}:
            raise InputError(f"{material_id}: lesion entries require id, label and findings")
        lesion_id = require_text(row["id"], f"{material_id} lesion id")
        label = row["label"]
        if type(label) is not int or label <= 0 or label in labels or lesion_id in ids:
            raise InputError(f"{material_id}: lesion ids and positive integer labels must be unique")
        lesions.append(Lesion(lesion_id, label, _finding_observations(row["findings"])))
        labels.add(label)
        ids.add(lesion_id)
    actual_labels = {int(label) for label in np.unique(data.labels) if label != 0}
    if labels != actual_labels:
        raise InputError(f"{material_id}: lesion ids require a one-to-one mapping to positive NPZ labels")
    return Material(material_id, data, record, tuple(lesions), provenance)


def load_materials(path, *, allow_missing_spacing=False):
    path = Path(path)
    manifest = load_json(path)
    if (not isinstance(manifest, dict) or set(manifest) != {"schema_version", "materials"}
            or manifest["schema_version"] != MATERIAL_SCHEMA or not isinstance(manifest["materials"], list)):
        raise InputError("expected t3-materials-1 with a materials list")
    materials = tuple(_material(record, path, allow_missing_spacing=allow_missing_spacing)
                      for record in manifest["materials"])
    if len({material.id for material in materials}) != len(materials):
        raise InputError("material ids must be unique")
    sources = [{"slice_sha256": material.data.sha256, "provenance": material.provenance} for material in materials]
    return materials, canonical_digest({"manifest": manifest, "sources": sources})


def unannotated_material(path, *, material_id, source_id, dataset, cancer_type, modality, scope):
    path = Path(path).resolve()
    record = {
        "id": material_id, "slice": str(path), "material_kind": UNANNOTATED_KIND, "source_id": source_id,
        "dataset": dataset, "cancer_type": cancer_type, "modality": modality, "scope": scope,
    }
    material = _material(record, path, allow_missing_spacing=True)
    digest = canonical_digest({"material": record, "slice_sha256": material.data.sha256})
    return (material,), digest


def automatic_localization_applies(purpose, source, rules, model_scope):
    kinds = {rule["kind"] for rule in rules}
    if "measurement_range" not in kinds or not kinds <= {"measurement_range", "batch_share"}:
        return False
    if purpose == "engineering_example":
        return source.get("provenance", {}).get("automatic_localization") == {
            "criterion": "model_target_presence_and_axial_diameter",
            "dataset": model_scope["dataset"], "cancer_type": model_scope["cancer_type"],
        }
    return purpose == "dispatch"


def auto_localization_authorization_purpose(rule_purpose, engineering_only):
    if rule_purpose == "review" and engineering_only is False:
        return "dispatch"
    return rule_purpose


def validate_dispatch_materials(materials, rule_set, matches, *, reference_id=None, tendency_id=None, lesion_id=None,
                                groups=(), include_ungrouped=True, require_covered_material=False):
    scope = rule_set.dispatch_scope
    if scope is None:
        return
    grouped_refs = {group["tendency_id"]: set(group["reference_ids"]) if "reference_ids" in group else None for group in groups}

    def requested(tendency, reference):
        references = grouped_refs.get(tendency)
        return (tendency_id in (None, tendency) and reference_id in (None, reference)
                and (include_ungrouped or tendency in grouped_refs)
                and (references is None or reference in references))

    cases = {(case["tendencyId"], case["referenceId"]): case for case in scope["cases"]
             if requested(case["tendencyId"], case["referenceId"]) and lesion_id in (None, case["lesionId"])}
    if not cases and (reference_id is not None or lesion_id is not None):
        raise InputError("T2 dispatch scope does not cover the requested reference and lesion")
    by_reference = {material.id: material for material in materials}
    if require_covered_material and not any(reference in by_reference for _, reference in cases):
        raise InputError("no supplied material is covered by the T2 dispatch scope for this batch")
    for (tendency, reference), case in cases.items():
        material = by_reference.get(reference)
        if material is None:
            continue
        description = f"{tendency}/{reference}"
        if material.data.sha256 != case["sliceSha256"]:
            raise InputError(f"{description}: source slice SHA-256 differs from the T2 dispatch scope")
        verified_localization = case.get("localization")
        if verified_localization is not None:
            localization = material.localization or {}
            if localization.get("status") != "localized" or localization.get("purpose") != "dispatch":
                raise InputError(f"{description}: T2 dispatch requires the independently approved localization "
                                 f"({localization.get('reason', 'approval missing')})")
            if any(localization.get(actual) != verified_localization[expected]
                   for expected, actual in _LOCALIZATION_DISPATCH_FIELDS.items()):
                raise InputError(f"{description}: localization approval, evaluation, prediction or review differs "
                                 "from the T2 dispatch scope")
        elif material.record["material_kind"] != "annotated_axial_ct":
            raise InputError(f"{description}: T2 dispatch requires the tested annotated slice")
        target = next((lesion for lesion in material.lesions if lesion.id == case["lesionId"]), None)
        if target is None or target.label != case["lesionLabel"]:
            raise InputError(f"{description}: source lesion ID or label differs from the T2 dispatch scope")

    for material, tendency, lesion in matches:
        key = (tendency.id, material.id)
        if requested(*key) and (key not in cases or lesion.id != cases[key]["lesionId"]):
            raise InputError(f"{tendency.id}/{material.id}: source lesion is outside the T2 dispatch scope")


def match(material, tendency, rule_set, lesion_id=None, *, failed_findings=None):
    automatic = material.record["material_kind"] == UNANNOTATED_KIND
    if material.data.spacing_mm is None and (automatic or tendency.requires_diameter_measurement):
        return None, ["source_spacing_missing"]
    if automatic:
        if material.localization is None:
            return None, ["automatic_localization_not_authorized"]
        if material.localization["status"] != "localized":
            return None, [material.localization["reason"]]
        authorized_use = auto_localization_authorization_purpose(rule_set.purpose, rule_set.engineering_only)
        if material.localization["purpose"] != authorized_use:
            return None, ["automatic_localization_purpose_mismatch"]
    if tendency.blocked:
        return None, list(tendency.blocked)
    if not CT_AXIAL_SCOPE.fullmatch(material.record["scope"].strip()) or material.record["modality"].strip().upper() != "CT":
        return None, ["unsupported_material_scope"]
    if rule_set.purpose == "dispatch" and material.record["material_kind"] != "annotated_axial_ct" and not automatic:
        return None, ["engineering_material_in_formal_dispatch"]
    if rule_set.purpose == "preflight" and material.record["material_kind"] != "synthetic":
        return None, ["t2_preflight_requires_fixture_material"]
    if automatic and not automatic_localization_applies(
        authorized_use, tendency.source, tendency.rules, material.localization["model"]["scope"],
    ):
        return None, ["automatic_localization_requires_independent_source_finding"]
    lesions = tuple(lesion for lesion in material.lesions if lesion_id is None or lesion.id == lesion_id)
    if not lesions:
        return None, ["source_lesion_missing"]
    if tendency.references is not None:
        if material.id not in tendency.references:
            return None, ["material_not_bound_to_t2_tendency"]
        ref = rule_set.references[material.id]
        identity = material.record.get("t2_reference") or {}
        if (identity.get("image_ref") != ref.get("imageRef") or identity.get("annotation_ref") != ref.get("annotationRef")
                or identity.get("cancer_type") != ref.get("cancerType")
                or str(ref.get("modality", "")).strip().upper() != material.record["modality"].strip().upper()
                or not CT_AXIAL_SCOPE.fullmatch(str(ref.get("scope", "")).strip())):
            return None, ["t2_material_identity_mismatch"]
        if automatic and identity.get("annotation_ref") != material.localization["annotation_ref"]:
            return None, ["t2_reference_not_bound_to_automatic_prediction"]
        if automatic and identity.get("cancer_type") != material.localization["model"]["scope"]["cancer_type"]:
            return None, ["t2_reference_outside_localization_scope"]
        if (automatic and identity.get("image_ref") != material.localization["image_ref"]
                and ref.get("npzSha256") != material.data.sha256):
            return None, ["t2_reference_not_bound_to_automatic_source"]
        bound_spacing = ref.get("pixelSpacingMm")
        if ((bound_spacing is not None and material.data.spacing_mm is not None and
             tuple(bound_spacing) != material.data.spacing_mm)
                or (bound_spacing is None and tendency.requires_diameter_measurement)):
            return None, ["t2_material_spacing_mismatch"]
        if ref.get("npzSha256") is not None and ref["npzSha256"] != material.data.sha256:
            return None, ["t2_material_content_mismatch"]
        lesions = tuple(lesion for lesion in lesions if lesion.id == ref.get("lesionRef"))
        if not lesions:
            return None, ["t2_lesion_correspondence_missing"]
    observations = [lesion.findings.get(tendency.id, {"status": "unverified"}) for lesion in lesions]
    for lesion, finding in zip(lesions, observations):
        if finding["status"] == ("model_localized" if automatic else "present"):
            return lesion, []
    if failed_findings is not None:
        failed_findings.extend({"lesion_id": lesion.id, "label": lesion.label, "status": finding["status"],
                                "basis": finding.get("basis")} for lesion, finding in zip(lesions, observations))
    if all(finding["status"] == "absent" for finding in observations):
        return None, ["source_finding_absent"]
    return None, ["source_finding_unverified"]
