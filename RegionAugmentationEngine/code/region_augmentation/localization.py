"""Bind a local image-only predictor to explicitly reviewed T3 inputs."""

from dataclasses import dataclass, replace
from hashlib import sha256
from io import BytesIO
from math import isfinite
from pathlib import Path
from zipfile import BadZipFile
import re

import numpy as np
from scipy import ndimage

from .io import InputError, atomic_output, canonical_digest, file_digest, load_json, require_text, write_bytes
from .materials import CT_AXIAL_SCOPE, UNANNOTATED_KIND, Lesion, automatic_localization_applies, read_slice


MODEL_SCHEMA = "t3-localization-model-1"
STUDY_SCHEMA = "t3-localization-independent-evaluation-1"
APPROVAL_SCHEMA = "t3-localization-approval-1"
_ADAPTER_NAME = "msd_colon_2d_v1"
_SCOPE_FIELDS = ("dataset", "cancer_type", "modality", "scope")
_CONNECTIVITY = np.ones((3, 3), dtype=bool)
_STUDY_CRITERIA = {
    "localization": {
        "positive_case_coverage", "micro_target_recall", "micro_target_precision", "matched_pair_median_dice",
        "matched_pair_median_hd95_mm", "negative_slice_specificity", "valid_prediction_attempt_rate",
    },
    "augmentation": {
        "reference_target_pass_rate", "prediction_target_pass_rate",
        "unsafe_prediction_candidates", "planned_augmentation_attempt_rate",
    },
}


def require_sha256(value, name):
    if not isinstance(value, str) or re.fullmatch("[0-9a-f]{64}", value) is None:
        raise InputError(f"{name} must be a lowercase SHA-256 digest")
    return value


def source_scope(row):
    scope = {field: require_text(row.get(field), f"localization {field}").strip() for field in _SCOPE_FIELDS}
    scope["modality"] = scope["modality"].upper()
    if CT_AXIAL_SCOPE.fullmatch(scope["scope"]):
        scope["scope"] = "single_axial_slice"
    return scope


def _verified_file(parent, record, name, *, confined=False):
    if not isinstance(record, dict) or set(record) != {"path", "sha256"}:
        raise InputError(f"{name} requires path and sha256")
    path = (parent / require_text(record["path"], f"{name} path")).resolve()
    if confined and not path.is_relative_to(parent.resolve()):
        raise InputError(f"{name} is outside the handoff")
    if file_digest(path) != require_sha256(record["sha256"], f"{name} sha256"):
        raise InputError(f"{name} has changed")
    return path


def validate_instances(labels, shape):
    labels = np.asarray(labels)
    if labels.shape != shape or labels.dtype.kind not in "iu" or np.any(labels < 0):
        raise InputError("localization labels must use non-negative integers on the source image grid")
    identifiers = np.unique(labels)
    for identifier in identifiers[identifiers != 0]:
        component = labels == identifier
        rows = np.flatnonzero(component.any(axis=1))
        cols = np.flatnonzero(component.any(axis=0))
        region = component[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
        if ndimage.label(region, structure=_CONNECTIVITY)[1] != 1:
            raise InputError(f"localization label {identifier} must identify one 8-connected instance")
    return labels


def read_instances(path, shape, *, expected_sha256=None):
    try:
        raw = Path(path).read_bytes()
        if expected_sha256 is not None and sha256(raw).hexdigest() != expected_sha256:
            raise InputError("label artifact has changed")
        with np.load(BytesIO(raw), allow_pickle=False) as source:
            if source.files != ["lesion_labels"]:
                raise InputError("label artifact must contain only lesion_labels")
            return validate_instances(source["lesion_labels"], shape)
    except (OSError, TypeError, ValueError, AttributeError, BadZipFile) as error:
        raise InputError(f"{path}: {error}") from error


def write_instances(path, labels):
    with atomic_output(path) as destination:
        np.savez_compressed(destination, lesion_labels=labels)


def _label_sha256(labels):
    content = sha256()
    content.update(labels.dtype.str.encode())
    content.update(str(labels.shape).encode())
    content.update(np.ascontiguousarray(labels).tobytes())
    return content.hexdigest()


@dataclass(frozen=True)
class LocalizationModel:
    identity: dict
    training_source_ids: tuple
    predictor: object

    def predict(self, source):
        if source.labels is not None:
            raise InputError("automatic localization expects an unannotated CT source")
        if source.spacing_mm is None:
            raise InputError("automatic localization requires physical row and column spacing")
        image = source.image.view()
        image.setflags(write=False)
        labels = self.predictor.predict(image, source.spacing_mm)
        return validate_instances(labels, image.shape)


def _load_adapter(name, artifact_path, expected_code_digest):
    if name != _ADAPTER_NAME:
        raise InputError("localization uses an unsupported inference adapter")
    if file_digest(Path(__file__).with_name("colon_locator.py")) != expected_code_digest:
        raise InputError("localization inference adapter has changed")
    from .colon_locator import ColonLocator

    return ColonLocator.from_file(artifact_path)


def load_localization_model(path, *, expected_sha256=None):
    path = Path(path)
    digest = file_digest(path)
    if expected_sha256 is not None and digest != expected_sha256:
        raise InputError("localization model manifest has changed")
    document = load_json(path)
    if file_digest(path) != digest:
        raise InputError("localization model manifest changed while loading")
    if not isinstance(document, dict) or document.get("schema_version") != MODEL_SCHEMA:
        raise InputError("expected a t3-localization-model-1 model manifest")
    scope = document.get("scope")
    if not isinstance(scope, dict) or set(scope) != set(_SCOPE_FIELDS):
        raise InputError("localization model scope requires dataset, cancer_type, modality and scope")
    scope = source_scope(scope)
    if scope["modality"] != "CT" or scope["scope"] != "single_axial_slice":
        raise InputError("localization model must accept a single axial CT plane")
    model_id = require_text(document.get("id"), "localization model id")
    version = require_text(document.get("version"), "localization model version")
    adapter = require_text(document.get("adapter"), "localization adapter")
    code_sha = require_sha256(document.get("adapter_sha256"), "localization adapter sha256")
    artifact_path = _verified_file(path.parent, document.get("artifact"), "localization model weights")
    sources = document.get("training_source_ids")
    if not isinstance(sources, list) or not sources:
        raise InputError("localization model must report the source IDs used for fitting or selection")
    training_sources = tuple(require_text(source, "localization training source ID") for source in sources)
    if len(set(training_sources)) != len(training_sources):
        raise InputError("localization training source IDs must be unique")
    predictor = _load_adapter(adapter, artifact_path, code_sha)
    artifact_digest = document["artifact"]["sha256"]
    if file_digest(artifact_path) != artifact_digest:
        raise InputError("localization model weights changed while loading")
    return LocalizationModel({
        "id": model_id, "version": version, "adapter": adapter, "adapter_sha256": code_sha,
        "artifact_sha256": artifact_digest, "manifest_sha256": digest, "scope": scope,
    }, training_sources, predictor)


def prediction_binding(material_id, source_id, data, labels, model):
    evidence = {
        "material_id": material_id, "source_id": source_id, "source_sha256": data.sha256,
        "grid_shape_rc": list(data.image.shape), "spacing_mm": list(data.spacing_mm),
        "lesion_labels_sha256": _label_sha256(labels), "model": model,
    }
    return {**evidence, "prediction_sha256": canonical_digest(evidence)}


@dataclass(frozen=True)
class LocalizationApproval:
    model: LocalizationModel
    purpose: str
    approval_sha256: str
    evaluation_sha256: str
    review_record_ref: str


def _criterion_passes(criterion):
    if not isinstance(criterion, dict) or criterion.get("status") != "pass":
        return False
    limits = set(criterion).intersection({"minimum", "maximum"})
    if len(limits) != 1:
        return False
    kind = limits.pop()
    actual, limit = criterion.get("actual"), criterion[kind]
    if any(type(value) not in (int, float) or not isfinite(value) for value in (actual, limit)):
        return False
    return actual >= limit if kind == "minimum" else actual <= limit


def _study_passes(evaluation):
    gates = evaluation.get("gates")
    if evaluation.get("engineering_eligible") is not True or not isinstance(gates, dict):
        return False
    for stage, required in _STUDY_CRITERIA.items():
        gate = gates.get(stage)
        if not isinstance(gate, dict) or gate.get("status") != "pass":
            return False
        criteria = gate.get("criteria")
        if not isinstance(criteria, dict) or not required <= set(criteria):
            return False
        if not all(_criterion_passes(criterion) for criterion in criteria.values()):
            return False
    return True


def load_localization_approval(path, expected_sha256, purpose):
    path = Path(path)
    if file_digest(path) != require_sha256(expected_sha256, "trusted localization approval sha256"):
        raise InputError("localization approval does not match the trusted SHA-256")
    document = load_json(path)
    if file_digest(path) != expected_sha256:
        raise InputError("localization approval changed while loading")
    if not isinstance(document, dict) or document.get("schema_version") != APPROVAL_SCHEMA:
        raise InputError("expected a t3-localization-approval-1 approval")
    if purpose not in ("engineering_example", "dispatch") or document.get("purpose") != purpose:
        raise InputError("localization approval does not authorize this rule purpose")
    review = require_text(document.get("review_record_ref"), "independent localization review record")
    eval_path = _verified_file(path.parent, document.get("evaluation"), "localization evaluation")
    evaluation = load_json(eval_path)
    eval_sha = document["evaluation"]["sha256"]
    if file_digest(eval_path) != eval_sha:
        raise InputError("localization evaluation changed while loading")
    if not isinstance(evaluation, dict) or evaluation.get("schema_version") != STUDY_SCHEMA:
        raise InputError("expected a t3-localization-independent-evaluation-1 report")
    if evaluation.get("cohort_kind") not in ("independent_real_ct", "controlled_fixture"):
        raise InputError("localization evaluation must disclose its cohort kind")
    if purpose == "dispatch" and evaluation["cohort_kind"] != "independent_real_ct":
        raise InputError("formal localization dispatch requires an independent real CT evaluation")
    if not _study_passes(evaluation):
        raise InputError("localization and subsequent augmentation must both pass the independent engineering evaluation")
    integrity = evaluation.get("integrity")
    if (not isinstance(integrity, dict)
            or any(integrity.get(field) is not True for field in
                   ("disjoint_from_model_development", "predictions_frozen_before_reference", "complete_reference_coverage"))):
        raise InputError("localization report does not establish independent and complete reference coverage")
    model_path = _verified_file(path.parent, document.get("model"), "localization model manifest")
    model = load_localization_model(model_path, expected_sha256=document["model"]["sha256"])
    if evaluation.get("model") != model.identity or document.get("scope") != model.identity["scope"]:
        raise InputError("approved scope, evaluation and loaded model identity must agree")
    return LocalizationApproval(model, purpose, expected_sha256, eval_sha, review)


def _skip(material, reason, diagnostic=None, *, action="supply_independent_lesion_annotation_or_skip"):
    result = {"status": "skipped", "reason": reason, "source_sha256": material.data.sha256,
              "action": action}
    if diagnostic is not None:
        result["diagnostic"] = diagnostic
    return replace(material, localization=result)


def _localize(material, approval, tendencies):
    try:
        scope = source_scope(material.record)
        source_id = require_text(material.record.get("source_id"), "localization source_id")
    except InputError as error:
        return _skip(material, "automatic_localization_scope_unverified", str(error))
    if scope != approval.model.identity["scope"]:
        return _skip(material, "automatic_localization_model_scope_mismatch")
    try:
        labels = approval.model.predict(material.data)
    except (ValueError, OSError, ArithmeticError, RuntimeError) as error:
        return _skip(material, "automatic_localization_prediction_failed", str(error))
    binding = prediction_binding(material.id, source_id, material.data, labels, approval.model.identity)
    result = {
        "status": "localized",
        "purpose": approval.purpose,
        **binding,
        "evaluation_sha256": approval.evaluation_sha256,
        "approval_sha256": approval.approval_sha256,
        "review_record_ref": approval.review_record_ref,
        "image_ref": f"t3-ct://slice/{material.data.sha256}",
        "annotation_ref": f"t3-automatic://prediction/{binding['prediction_sha256']}",
    }
    identifiers = [int(label) for label in np.unique(labels) if label != 0]
    if not identifiers:
        return replace(material, localization={
            **result, "status": "skipped", "reason": "automatic_localization_empty_prediction",
            "action": "supply_independent_lesion_annotation_or_skip",
        })
    observations = {
        tendency.id: {"status": "model_localized", "basis": result["annotation_ref"],
                      "evidence_kind": "automatic_localization"}
        for tendency in tendencies
        if automatic_localization_applies(approval.purpose, tendency.source, tendency.rules, approval.model.identity["scope"])
    }
    lesions = tuple(Lesion(f"auto-{label}", label, observations) for label in identifiers)
    return replace(material, data=replace(material.data, labels=labels), lesions=lesions, localization=result)


def resolve_localizations(materials, materials_digest, *, purpose, tendencies=(), path=None, expected_sha256=None):
    if not any(material.record["material_kind"] == UNANNOTATED_KIND for material in materials):
        return materials, materials_digest
    approval = None
    reason = "automatic_localization_not_authorized"
    diagnostic = None
    if path is not None or expected_sha256 is not None:
        try:
            if path is None or expected_sha256 is None:
                raise InputError("provide both the localization approval and its independently trusted SHA-256")
            approval = load_localization_approval(path, expected_sha256, purpose)
        except (OSError, ValueError, ImportError, RuntimeError, BadZipFile) as error:
            reason = "automatic_localization_approval_invalid"
            diagnostic = str(error)
    resolved = []
    for material in materials:
        if material.record["material_kind"] == UNANNOTATED_KIND:
            if material.data.spacing_mm is None:
                material = _skip(material, "source_spacing_missing", action="supply_physical_pixel_spacing_metadata_or_skip")
            elif approval is None:
                material = _skip(material, reason, diagnostic)
            else:
                material = _localize(material, approval, tendencies)
        resolved.append(material)
    bindings = [{"material_id": material.id, **material.localization} for material in resolved if material.localization]
    return tuple(resolved), canonical_digest({"source_manifest": materials_digest, "automatic_localization": bindings})


def _artifact_record(root, path):
    return {"path": str(path.relative_to(root)), "sha256": file_digest(path)}


def archive_localized_source(root, materials_path, material):
    """Preserve the raw CT, the bound prediction and the exact search input."""
    result = material.localization
    source_file = Path(materials_path).parent / material.record["slice"]
    raw_bytes = source_file.read_bytes()
    if sha256(raw_bytes).hexdigest() != material.data.sha256:
        raise InputError(f"{material.id}: unannotated input slice changed during generation")
    source = root / f"assets/raw-source-{material.data.sha256}.npz"
    write_bytes(source, raw_bytes)
    key = result["prediction_sha256"]
    prediction = root / f"assets/localization-labels-{key}.npz"
    write_instances(prediction, material.data.labels)
    annotated = root / f"assets/localized-source-{key}.npz"
    arrays = {"image": material.data.image, "lesion_labels": material.data.labels, "spacing_mm": material.data.spacing_mm}
    if material.data.allowed is not None:
        arrays["allowed_mask"] = material.data.allowed
    if material.data.protected is not None:
        arrays["protected_mask"] = material.data.protected
    with atomic_output(annotated) as destination:
        np.savez_compressed(destination, **arrays)
    evidence = {**result, "raw_slice": _artifact_record(root, source), "label_artifact": _artifact_record(root, prediction)}
    return _artifact_record(root, annotated), evidence


def verify_localized_source(root, original, source, material_id):
    result = original.get("localization")
    if not isinstance(result, dict) or result.get("status") != "localized" or result.get("material_id") != material_id:
        raise InputError("automatically localized source is missing its prediction binding")
    model = result.get("model")
    if not isinstance(model, dict) or not isinstance(model.get("scope"), dict):
        raise InputError("automatically localized source is missing the reviewed model scope")
    source_id = require_text(result.get("source_id"), "automatically localized source ID")
    artifact_paths = []
    for name in ("raw_slice", "label_artifact"):
        artifact_paths.append(_verified_file(root, result.get(name), f"automatic localization {name}", confined=True))
    raw = read_slice(artifact_paths[0], allow_unannotated=True)
    labels = read_instances(artifact_paths[1], raw.image.shape, expected_sha256=result["label_artifact"]["sha256"])
    evidence = prediction_binding(material_id, source_id, raw, labels, model)
    if (raw.labels is not None or raw.spacing_mm != source.spacing_mm or raw.image.dtype != source.image.dtype
            or labels.dtype != source.labels.dtype or not np.array_equal(raw.image, source.image)
            or not np.array_equal(labels, source.labels) or not np.array_equal(raw.allowed, source.allowed)
            or not np.array_equal(raw.protected, source.protected)
            or any(result.get(key) != value for key, value in evidence.items())
            or result.get("image_ref") != f"t3-ct://slice/{raw.sha256}"
            or result.get("annotation_ref") != f"t3-automatic://prediction/{evidence['prediction_sha256']}"):
        raise InputError("raw CT and prediction do not reproduce the localized search input")
    require_sha256(result.get("evaluation_sha256"), "automatic localization evaluation sha256")
    require_sha256(result.get("approval_sha256"), "automatic localization approval sha256")
    require_text(result.get("review_record_ref"), "automatic localization review record")
    return result
