"""Read the archived sources of a T3 handoff and T2's confirmed rules."""

from dataclasses import dataclass
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import subprocess


T2_READER = Path(__file__).resolve().parents[3] / "ConstraintModelingAgent/code/src/handoff.mjs"
MANIFEST_SCHEMA = "t3-candidate-handoff-1"
EXAMPLE_SCHEMA = "t3-example-rules-1"
RULE_SCHEMA = "t2-verification-rule-1"
SHA256 = re.compile(r"[0-9a-f]{64}")
AXIAL_CT = re.compile(r"(?:single[-_ ]axial[-_ ]slice|axial[-_ ]slice|"
                      r"(?:单张|单幅|单个|单)?轴位(?:\s*CT\s*)?(?:切片|图像|层面)|轴位单(?:切片|层面))", re.I)


class ScreeningError(ValueError):
    """A T4 input is incomplete, inconsistent or outside the requested operation."""


def require(condition, message):
    if not condition:
        raise ScreeningError(message)


def is_text(value):
    return isinstance(value, str) and bool(value.strip())


def is_count(value):
    return type(value) is int and 0 <= value <= 2**53 - 1


def is_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def is_digest(value):
    return isinstance(value, str) and SHA256.fullmatch(value) is not None


def index_rows(rows, key, description):
    require(isinstance(rows, list), f"{description} must be a list")
    result = {}
    for row in rows:
        require(isinstance(row, dict) and is_text(row.get(key)), f"{description} require {key}")
        require(row[key] not in result, f"{description} repeat {key} {row[key]}")
        result[row[key]] = row
    return result


def canonical_digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(encoded.encode("utf-8")).hexdigest()


def _unique_fields(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "JSON contains a duplicate field")
    return result


def _finite_float(value):
    number = float(value)
    require(math.isfinite(number), f"JSON number {value} is not finite")
    return number


def read_json(data, name):
    try:
        value = json.loads(data, object_pairs_hook=_unique_fields, parse_constant=_finite_float, parse_float=_finite_float)
        require(isinstance(value, dict), "expected a JSON object")
        return value
    except (ValueError, UnicodeError) as error:
        raise ScreeningError(f"{name}: {error}") from error


def read_bytes(path):
    try:
        return Path(path).read_bytes()
    except OSError as error:
        raise ScreeningError(f"cannot read {path}: {error}") from error


def read_document(value):
    if isinstance(value, dict):
        return value
    return read_json(read_bytes(value), str(value))


def artifact(root, record, description):
    require(isinstance(record, dict) and is_text(record.get("path")) and is_digest(record.get("sha256")),
            f"{description} requires a path and SHA-256 digest")
    path = (root / record["path"]).resolve()
    require(not Path(record["path"]).is_absolute() and path.is_relative_to(root),
            f"{description} must be within the manifest directory")
    return {"path": str(path), "sha256": record["sha256"]}


def asset_bytes(record):
    data = read_bytes(record["path"])
    require(sha256(data).hexdigest() == record["sha256"], f"asset digest mismatch for {record['path']}")
    return data


def _official_reader(data, *, purpose, expected_binding=None):
    require(purpose in ("preflight", "dispatch", "review"), "unknown T2 handoff purpose")
    script = (
        "import { readHandoff } from " + json.dumps(T2_READER.as_uri()) + ";"
        "try { let input = ''; process.stdin.setEncoding('utf8'); "
        "for await (const chunk of process.stdin) input += chunk; const view = readHandoff(input, "
        "{consumer: 'T4', purpose: process.argv[1], expectedBinding: JSON.parse(process.argv[2])});"
        "console.log(JSON.stringify(view)); } catch (error) { "
        "console.error(`${error.code ?? 'invalid_handoff'} ${error.message}`); process.exitCode = 1; }"
    )
    try:
        completed = subprocess.run(
            ["node", "--input-type=module", "--eval", script, purpose, json.dumps(expected_binding)],
            input=data, capture_output=True, timeout=45, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ScreeningError(f"could not run the official T2 T4 reader: {error}") from error
    require(completed.returncode == 0,
            f"official T2 T4 reader refused {purpose}: {completed.stderr.decode('utf-8', errors='replace').strip()}")
    result = read_json(completed.stdout, "official T2 T4 reader output")
    require(result.get("consumer") == "T4", "unexpected consumer from the official T2 reader")
    return result


def read_t2_handoff(path, *, purpose="review", expected_binding=None):
    """Verify and read a T2 bundle using its official T4 entry point."""
    if expected_binding is not None:
        require(isinstance(expected_binding, dict) and bool(expected_binding), "expected_binding must be a nonempty object")
    return _official_reader(read_bytes(path), purpose=purpose, expected_binding=expected_binding)


def read_preflight(path, *, expected_binding=None):
    """Read the official engineering preflight view, with optional exact version fields."""
    return read_t2_handoff(path, purpose="preflight", expected_binding=expected_binding)


@dataclass(frozen=True)
class RuleAuthority:
    binding: dict
    target_count: int
    candidate_limit: int
    tendencies: dict
    references: dict
    purpose: str
    engineering_only: bool
    snapshot: dict
    requirements: list

    @property
    def reading_output(self):
        return self.snapshot.get("confirmed_values", {}).get("readingOutput")


def _engineering_rules(data):
    document = read_json(data, "archived engineering rules")
    require(document.get("schema_version") == EXAMPLE_SCHEMA, f"expected {EXAMPLE_SCHEMA}")
    task_id = document.get("task_id")
    target, cap = document.get("target_count"), document.get("candidate_limit")
    require(is_text(task_id) and is_count(target) and is_count(cap), "invalid engineering task identity or counts")
    rows = index_rows(document.get("tendencies"), "id", "engineering tendencies")
    require(bool(rows), "engineering rules have no tendencies")
    tendencies = {}
    for key, row in rows.items():
        text, source, limits = row.get("original_text"), row.get("source"), row.get("interval_mm")
        require(is_text(text) and isinstance(source, dict) and source.get("kind") == "engineering_example"
                and is_text(source.get("reference")), f"engineering tendency {key} has invalid provenance")
        require(isinstance(limits, list) and len(limits) == 2 and all(is_number(value) for value in limits)
                and 0 <= limits[0] <= limits[1], f"invalid diameter interval for {key}")
        version = canonical_digest(row)
        tendencies[key] = {
            "id": key, "version": version, "original_text": text, "adopted_text": text,
            "source": {"id": key, "originalText": text, "provenance": source},
            "rules": [{
                "id": f"{key}-diameter", "kind": "measurement_range", "metric": "max_axial_diameter",
                "interval": {"lower": float(limits[0]), "upper": float(limits[1]), "unit": "mm", "closed": True},
                "tendencyId": key, "tendencyVersion": version, "schemaVersion": EXAMPLE_SCHEMA, "engineeringOnly": True,
            }],
        }
    binding = {
        "task_id": task_id, "config_id": task_id, "config_revision": 1, "config_digest": canonical_digest(document),
        "evidence_version": canonical_digest(document["tendencies"]), "model_version": EXAMPLE_SCHEMA,
        "rules_version": canonical_digest([row["rules"] for row in tendencies.values()]),
    }
    return RuleAuthority(binding, target, cap, tendencies, {}, "engineering_example", True, {}, [])


def _t2_rules(view, *, allow_probe=False):
    snapshot, model = view["snapshot"], view.get("model")
    values = snapshot["confirmed_values"]
    require(allow_probe or view.get("modelValid") is True, "T2 model did not pass validation")
    require(isinstance(model, dict) and model.get("schemaVersion") == "t2-dynamic-model-1"
            and model.get("augmentation", {}).get("scope") == "annotated_single_axial_slice",
            "T2 model is outside the single annotated axial slice scope")
    references = index_rows(values.get("references"), "id", "confirmed references")
    require(snapshot["input_references"].get("reference_images") == values["references"],
            "T2 confirmed reference lists disagree")
    sources = index_rows(snapshot.get("tendencies"), "id", "selected T2 tendencies")
    entries = index_rows(model.get("tendencies"), "tendencyId", "T2 model tendencies")
    decisions = index_rows(values.get("tendencyDecisions"), "tendencyId", "T2 tendency decisions")
    selected = {key for key, value in decisions.items() if value.get("selected") is True}
    require(sources.keys() == entries.keys() == selected, "T2 selected sources differ from the modeled tendencies")
    rules = index_rows(view.get("rules"), "id", "T2 verification rules")
    target, cap = values.get("targetCount"), values.get("candidateLimit")
    task_rules = [rule for rule in rules.values() if rule.get("tendencyId") is None]
    require(is_count(target) and is_count(cap) and len(task_rules) == 1, "T2 task counts are not bound to a rule")
    count = task_rules[0]
    require(count.get("kind") == "task_counts" and count.get("targetCount") == target
            and count.get("candidateLimit") == cap and count.get("unchangedImage") == {"candidates": 1, "newSamples": 0}
            and count.get("candidateCountBasis") == "all_candidates_across_all_rounds_including_unchanged"
            and count.get("selectionCountBasis") == "unique_newly_selected_qualified_image_text_pairs_across_rounds",
            "T2 task count rule does not match the confirmed counts and count basis")
    by_tendency = {key: [] for key in entries}
    for rule in rules.values():
        key = rule.get("tendencyId")
        require(rule.get("schemaVersion") == RULE_SCHEMA and (key is None or key in by_tendency),
                f"T2 rule {rule['id']} has an unsupported schema or unbound tendency")
        if key is not None:
            by_tendency[key].append(rule)
    tendencies = {}
    for key, entry in entries.items():
        source = sources[key]
        original, adopted, version = entry.get("originalText"), entry.get("adoptedText"), entry.get("tendencyVersion")
        source_ref = source.get("sourceRef")
        candidate_rules = by_tendency[key]
        require(is_digest(version) and is_text(original) and is_text(adopted) and bool(source_ref)
                and original == source.get("originalText") and source_ref == entry.get("sourceRef")
                and adopted == decisions[key].get("text"), f"T2 source or confirmed wording differs for {key}")
        recorded_ids = entry.get("ruleIds")
        require(isinstance(recorded_ids, list) and sorted(recorded_ids) == sorted(rule["id"] for rule in candidate_rules),
                f"T2 rules differ from model for {key}")
        for rule in candidate_rules:
            ref_ids = rule.get("applicability", {}).get("referenceIds", [])
            require(isinstance(ref_ids, list) and all(ref in references for ref in ref_ids)
                    and rule.get("tendencyVersion") == version and rule.get("sourceRef") == source_ref
                    and rule.get("originalText") == original and rule.get("adoptedText") == adopted,
                    f"T2 rule {rule['id']} differs from the full confirmed tendency binding")
        tendencies[key] = {
            "id": key, "version": version, "original_text": original, "adopted_text": adopted,
            "source": source, "rules": candidate_rules,
        }
    return RuleAuthority(view["binding"], target, cap, tendencies, references, view["purpose"],
                         view["engineeringOnly"], snapshot, values.get("requirements") or [])


def generation_authority(manifest, root):
    rule_record = artifact(root, manifest.get("rule_source"), "archived rule source")
    data = asset_bytes(rule_record)
    rule_purpose = manifest.get("rule_purpose")
    probe = manifest.get("purpose") == "t2_capability_probe"
    binding = manifest.get("binding")
    require(isinstance(binding, dict) and bool(binding), "manifest is missing its generation binding")
    if rule_purpose == "engineering_example":
        authority = _engineering_rules(data)
    else:
        require(rule_purpose in ("preflight", "dispatch") or (rule_purpose == "review" and probe),
                "T3 candidates require a generation or capability-probe rule source")
        view = _official_reader(data, purpose=rule_purpose, expected_binding=binding)
        authority = _t2_rules(view, allow_probe=probe)
    require(authority.binding == binding and authority.purpose == rule_purpose
            and manifest.get("task_id") == binding.get("task_id")
            and authority.engineering_only is manifest.get("engineering_only")
            and authority.target_count == manifest.get("target_count")
            and authority.candidate_limit == manifest.get("cumulative_batch_candidate_limit"),
            "archived rules and manifest differ in task, purpose, versions, or confirmed counts")
    return authority, rule_record


def revised_authority(path, generation):
    path = Path(path).resolve()
    data = read_bytes(path)
    expected = {key: generation.binding[key] for key in ("task_id", "config_id")}
    view = _official_reader(data, purpose="review", expected_binding=expected)
    authority = _t2_rules(view)
    require(authority.engineering_only is generation.engineering_only,
            "new T2 review and original generation differ in task mode")
    require(authority.binding["config_revision"] > generation.binding["config_revision"]
            and authority.binding["rules_version"] != generation.binding["rules_version"],
            "recheck requires changed rules and a later confirmed T2 revision")
    return authority, {"path": str(path), "sha256": sha256(data).hexdigest()}


def archived_review_authority(record, expected_binding):
    require(isinstance(record, dict) and is_text(record.get("path")) and is_digest(record.get("sha256")),
            "historical T2 review source has no verified path and digest")
    view = _official_reader(asset_bytes(record), purpose="review", expected_binding=expected_binding)
    require(view["binding"] == expected_binding, "historical T2 review source differs from its prior binding")
    return _t2_rules(view)
