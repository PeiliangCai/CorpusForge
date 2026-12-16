"""Read engineering rules or a version-bound handoff from the T2 workbench."""

from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
import subprocess
from unicodedata import normalize

from .io import InputError, canonical_digest, load_json, require_count, require_text


EXAMPLE_SCHEMA = "t3-example-rules-1"
T2_RULE_SCHEMA = "t2-verification-rule-1"
T2_READER = Path(__file__).resolve().parents[3] / "ConstraintModelingAgent/code/src/handoff.mjs"
_DIAMETER_INCREASE = re.compile(
    r"(?:候选(?:图像|图)?同一病灶的最大轴位长径比原图至少增加\s*"
    r"|candidate max_axial_diameter\s*-\s*source max_axial_diameter\s*>=\s*)"
    r"([0-9]+(?:\.[0-9]+)?)\s*(?:mm|毫米)[。.]?", re.IGNORECASE,
)


@dataclass(frozen=True)
class Tendency:
    id: str
    version: str
    source: dict
    adopted_text: str
    rules: tuple
    interval_mm: tuple | None
    review_rule_ids: tuple = ()
    references: frozenset | None = None
    blocked: tuple = ()
    diameter_strengthening: tuple = ()

    @property
    def requires_diameter_measurement(self):
        return self.interval_mm is not None or bool(self.diameter_strengthening)

    def handoff(self):
        return {
            "id": self.id, "version": self.version, "source": self.source,
            "original_text": self.source["originalText"], "adopted_text": self.adopted_text,
            "rules": list(self.rules), "t4_review_rule_ids": list(self.review_rule_ids),
        }


@dataclass(frozen=True)
class RuleSet:
    task_id: str
    target_count: int
    candidate_limit: int
    binding: dict
    tendencies: tuple
    references: dict
    purpose: str
    engineering_only: bool
    source_path: Path
    dispatch_scope: dict | None = None


def _bounds(lower, upper):
    values = (lower, upper)
    if any(type(value) not in (int, float) or not math.isfinite(value) for value in values):
        raise InputError("the long diameter interval must have two finite numeric endpoints")
    if not 0 <= lower <= upper:
        raise InputError("the long diameter interval must be closed and ordered in millimetres")
    return float(lower), float(upper)


def load_example_rules(path):
    path = Path(path)
    document = load_json(path)
    allowed_fields = {"schema_version", "task_id", "target_count", "candidate_limit", "tendencies"}
    if not isinstance(document, dict) or document.get("schema_version") != EXAMPLE_SCHEMA or set(document) - allowed_fields:
        raise InputError("expected t3-example-rules-1 with only the documented fields")
    task_id = require_text(document.get("task_id"), "task_id")
    target = require_count(document.get("target_count"), "target_count")
    cap = require_count(document.get("candidate_limit"), "candidate_limit")
    rows = document.get("tendencies")
    if not isinstance(rows, list) or not rows:
        raise InputError("at least one engineering example tendency is required")
    tendencies = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"id", "original_text", "source", "interval_mm"}:
            raise InputError("engineering tendencies require id, original_text, source and interval_mm")
        tendency_id = require_text(row["id"], "tendency id")
        original_text = require_text(row["original_text"], "complete tendency text")
        provenance = row["source"]
        if not isinstance(provenance, dict) or provenance.get("kind") != "engineering_example":
            raise InputError("example rules must be marked engineering_example")
        require_text(provenance.get("reference"), "engineering example reference")
        endpoints = row["interval_mm"]
        if not isinstance(endpoints, list) or len(endpoints) != 2:
            raise InputError("engineering interval_mm requires two endpoints")
        lower, upper = _bounds(*endpoints)
        if tendency_id in tendencies:
            raise InputError(f"duplicate tendency id {tendency_id}")
        source = {"id": tendency_id, "originalText": original_text, "provenance": provenance}
        version = canonical_digest(row)
        rule = {
            "id": f"{tendency_id}-diameter", "kind": "measurement_range", "metric": "max_axial_diameter",
            "interval": {"lower": lower, "upper": upper, "unit": "mm", "closed": True},
            "tendencyId": tendency_id, "tendencyVersion": version,
            "schemaVersion": EXAMPLE_SCHEMA, "engineeringOnly": True,
        }
        tendencies[tendency_id] = Tendency(tendency_id, version, source, original_text, (rule,), (lower, upper))
    binding = {
        "task_id": task_id, "config_id": task_id, "config_revision": 1,
        "config_digest": canonical_digest(document), "evidence_version": canonical_digest(rows),
        "model_version": EXAMPLE_SCHEMA, "rules_version": canonical_digest([tendency.rules for tendency in tendencies.values()]),
    }
    return RuleSet(task_id, target, cap, binding, tuple(tendencies.values()), {}, "engineering_example", True, path)


def read_t2(path, *, consumer="T3", purpose="preflight", expected_binding=None):
    if purpose not in ("preflight", "dispatch", "review") or consumer not in ("T3", "T4"):
        raise InputError("invalid T2 handoff purpose or consumer")
    try:
        process = subprocess.run(["node", str(T2_READER), consumer, str(Path(path).resolve()), purpose],
                                 encoding="utf-8", capture_output=True, check=False, timeout=45)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise InputError(f"cannot run the official T2 handoff reader: {error}") from error
    if process.returncode:
        raise InputError(f"official T2 {consumer} reader refused {purpose}: {process.stderr.strip()}")
    try:
        result = json.loads(process.stdout)
    except json.JSONDecodeError as error:
        raise InputError("the official T2 reader did not return a JSON view") from error
    if result.get("consumer") != consumer or result.get("purpose") != purpose:
        raise InputError("the official T2 reader returned a different view")
    if expected_binding is not None:
        if not isinstance(expected_binding, dict) or not expected_binding:
            raise InputError("expected T2 binding must contain one or more version fields")
        actual_binding = result["binding"]
        if any(key not in actual_binding or actual_binding[key] != value for key, value in expected_binding.items()):
            raise InputError("T2 handoff differs from the expected task or version binding")
    return result


def _measurement(rule):
    interval = rule.get("interval")
    observation = rule.get("observation", {})
    if (rule.get("metric") != "max_axial_diameter" or not isinstance(interval, dict)
            or interval.get("unit") != "mm" or interval.get("closed") is not True
            or observation.get("type") != "external_candidate_measurement"
            or observation.get("scope") != "single_axial_slice"
            or observation.get("unit") != "mm" or observation.get("sourceMustMeetTargetRange") is not False):
        raise InputError(f"unsupported T2 measurement semantics for {rule['id']}")
    return _bounds(interval.get("lower"), interval.get("upper"))


def _finding_ready(rule, baseline):
    review = rule.get("review", {})
    return (rule.get("status") == "ready_for_independent_review" and rule.get("baseline") == baseline
            and review.get("method") == "compare_annotated_same_lesion_on_source_and_candidate_under_matched_conditions"
            and all(review.get(key) is True for key in ("wholeStatement", "preserveConjunctionAndAlternatives",
                                                         "preserveNegationAndUncertainty", "useOriginalApplicability")))


def diameter_strengthening_minimum_mm(rule):
    """Read an explicit, confirmed same-lesion long-diameter increase criterion."""
    if (rule.get("kind") != "strengthen_finding" or rule.get("valueAuthority") != "confirmed_requirement"
            or not _finding_ready(rule, "compare_source_and_candidate_under_same_review_conditions")):
        return None
    review = rule["review"]
    criterion = review.get("criterion")
    if (review.get("criterionBasis") != "confirmed_criterion" or not isinstance(criterion, str)
            or criterion != rule.get("confirmedRequirement", {}).get("criterion")):
        return None
    match = _DIAMETER_INCREASE.fullmatch(normalize("NFKC", criterion).strip())
    if match is None:
        return None
    minimum = float(match[1])
    return minimum if math.isfinite(minimum) and minimum > 0 else None


def _t2_tendency(source, model_entry, rules, reference_ids, *, diagnostic=False):
    tendency_id = source["id"]
    version = require_text(model_entry.get("tendencyVersion"), "T2 tendency version")
    original = require_text(source.get("originalText"), "complete T2 tendency")
    adopted = require_text(model_entry.get("adoptedText"), "complete T2 adopted tendency")
    if model_entry.get("originalText") != original or model_entry.get("sourceRef") != source.get("sourceRef"):
        raise InputError(f"T2 model and source differ for {tendency_id}")
    if not source.get("sourceRef") or set(model_entry.get("ruleIds", [])) != {rule["id"] for rule in rules}:
        raise InputError(f"T2 model and rules differ for {tendency_id}")
    blockers = []
    if model_entry.get("status") != "rules_available":
        blockers.append(f"t2_tendency_{model_entry.get('status', 'unknown')}")
    measurements = []
    strengthening = []
    preserves_finding = False
    review = []
    allowed_refs = set(reference_ids)
    for rule in rules:
        if (rule.get("tendencyVersion") != version or rule.get("originalText") != original
                or rule.get("adoptedText") != adopted or rule.get("sourceRef") != source["sourceRef"]):
            raise InputError(f"T2 rule {rule['id']} differs from the bound complete tendency")
        applicability = rule.get("applicability", {})
        applicable = applicability.get("referenceIds", [])
        if not isinstance(applicable, list) or not set(applicable) <= reference_ids:
            raise InputError(f"unbound references in T2 rule {rule['id']}")
        if rule["kind"] == "batch_share":
            review.append(rule["id"])
            continue
        allowed_refs.intersection_update(applicable)
        if applicability.get("sameLesion") is not True:
            blockers.append(f"unsupported_lesion_scope:{rule['id']}")
            continue
        if rule["kind"] == "measurement_range":
            try:
                measurements.append(_measurement(rule))
            except InputError:
                if not diagnostic:
                    raise
                blockers.append(f"unsupported_t2_measurement_semantics:{rule['id']}")
        elif rule["kind"] == "preserve_finding":
            if _finding_ready(rule, "recognizable_variant_of_source_finding"):
                preserves_finding = True
                review.append(rule["id"])
            else:
                blockers.append(f"unresolved_qualitative_rule:{rule['id']}")
        elif rule["kind"] == "strengthen_finding":
            review.append(rule["id"])
            minimum = diameter_strengthening_minimum_mm(rule)
            if minimum is None:
                blockers.append(f"strengthening_requires_supported_same_lesion_measurement:{rule['id']}")
            else:
                strengthening.append((rule["id"], minimum))
        else:
            blockers.append(f"unsupported_t2_rule:{rule['kind']}:{rule['id']}")
    interval = None
    if measurements:
        lower, upper = max(value[0] for value in measurements), min(value[1] for value in measurements)
        if diagnostic and lower > upper:
            blockers.append("incompatible_t2_measurement_intervals")
        else:
            interval = _bounds(lower, upper)
    if not (measurements or preserves_finding or strengthening or blockers):
        blockers.append("no_supported_candidate_generation_rule")
    return Tendency(tendency_id, version, source, adopted, tuple(rules), interval, tuple(review),
                    frozenset(allowed_refs), tuple(blockers), tuple(strengthening))


def load_t2_rules(path, *, purpose, expected_binding=None):
    if purpose not in ("preflight", "dispatch"):
        raise InputError("T2 generation requires a preflight or dispatch handoff")
    path = Path(path)
    view = read_t2(path, purpose=purpose, expected_binding=expected_binding)
    if view.get("modelValid") is not True:
        raise InputError("T2 model did not pass validation")
    if purpose == "dispatch" and (view.get("capabilityStatus") != "pass" or view.get("generationReady") is not True
                                   or view.get("engineeringOnly") is not False):
        raise InputError("T2 dispatch requires formal generation readiness and capability validation")
    if purpose == "dispatch" and not view.get("dispatchScope"):
        raise InputError("T2 dispatch has no verified trial scope; run a capability probe and export dispatch again "
                         "from the existing confirmation")
    return _rules_from_t2_view(path, view, purpose)


def load_t2_capability_rules(path, *, purpose, expected_binding=None):
    if purpose not in ("review", "preflight"):
        raise InputError("T3 capability probes require a T2 review or preflight handoff")
    path = Path(path)
    view = read_t2(path, purpose=purpose, expected_binding=expected_binding)
    return _rules_from_t2_view(path, view, purpose, diagnostic=True), view


def _rules_from_t2_view(path, view, purpose, *, diagnostic=False):
    model = view.get("model")
    variables = model.get("decisionVariables", []) if isinstance(model, dict) else []
    if (not isinstance(model, dict) or model.get("schemaVersion") != "t2-dynamic-model-1"
            or model.get("augmentation", {}).get("scope") != "annotated_single_axial_slice"
            or [variable.get("kind") for variable in variables] != ["T3_local_spatial_deformation"]):
        raise InputError("T2 model is outside the annotated single-axial-slice local-deformation scope")
    snapshot = view["snapshot"]
    values = snapshot["confirmed_values"]
    references = values["references"]
    if snapshot["input_references"].get("reference_images") != references:
        raise InputError("T2 reference images differ from the confirmed values")
    refs_by_id = {ref["id"]: ref for ref in references}
    if len(refs_by_id) != len(references):
        raise InputError("T2 model has repeated reference identifiers")
    sources = {source["id"]: source for source in snapshot["tendencies"]}
    model_tendencies = {row["tendencyId"]: row for row in model["tendencies"]}
    decisions = {row["tendencyId"]: row["text"] for row in values["tendencyDecisions"] if row["selected"]}
    if (not sources or len(sources) != len(snapshot["tendencies"]) or len(model_tendencies) != len(model["tendencies"])
            or set(model_tendencies) != set(sources)
            or decisions != {key: item["adoptedText"] for key, item in model_tendencies.items()}):
        raise InputError("T2 model does not match the selected complete tendencies")
    all_rules = view["rules"]
    if (not isinstance(all_rules, list) or len({rule["id"] for rule in all_rules}) != len(all_rules)
            or any(rule.get("schemaVersion") != T2_RULE_SCHEMA for rule in all_rules)):
        raise InputError("T2 rules use unsupported versions or repeated rule identifiers")
    task_rules = [rule for rule in all_rules if rule.get("tendencyId") is None]
    target = require_count(values.get("targetCount"), "T2 target count")
    cap = require_count(values.get("candidateLimit"), "T2 cumulative candidate limit")
    if (len(task_rules) != 1 or task_rules[0].get("kind") != "task_counts"
            or task_rules[0].get("targetCount") != target or task_rules[0].get("candidateLimit") != cap
            or task_rules[0].get("unchangedImage") != {"candidates": 1, "newSamples": 0}
            or task_rules[0].get("candidateCountBasis") != "all_candidates_across_all_rounds_including_unchanged"
            or task_rules[0].get("selectionCountBasis") != "unique_newly_selected_qualified_image_text_pairs_across_rounds"):
        raise InputError("T2 count rule is missing, unsupported or differs from the confirmed values")
    grouped = {key: [] for key in sources}
    for rule in all_rules:
        if rule.get("tendencyId") is not None:
            if rule["tendencyId"] not in grouped:
                raise InputError(f"T2 rule {rule['id']} is not bound to a selected tendency")
            grouped[rule["tendencyId"]].append(rule)
    tendencies = tuple(_t2_tendency(source, model_tendencies[key], grouped[key], set(refs_by_id), diagnostic=diagnostic)
                       for key, source in sources.items())
    return RuleSet(snapshot["task_id"], target, cap, view["binding"], tendencies, refs_by_id, purpose,
                   view["engineeringOnly"], path, view.get("dispatchScope") if purpose == "dispatch" else None)
