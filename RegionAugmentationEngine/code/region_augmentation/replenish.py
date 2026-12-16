"""Turn a version-bound T4 shortfall into a directed successor batch round."""

from collections import defaultdict
from dataclasses import asdict, replace
from pathlib import Path

from .io import InputError, canonical_digest, file_digest, load_json, require_count, require_text, write_json
from .ledger import BatchLedger
from .materials import validate_dispatch_materials
from .pipeline import HANDOFF_SCHEMA, handoff, run_search


_MAX_SEEDS = 16
_DIRECTIVE_FIELDS = {"round_id", "round_number", "missing_count", "requested_candidate_count", "groups",
                     "parent_manifest_sha256"}
_GROUP_FIELDS = {"tendency_id", "tendency_version", "missing_count", "requested_candidate_count", "reference_ids"}


def _validate_feedback(feedback, context, rules, materials):
    if not isinstance(feedback, dict) or feedback.get("schema_version") != "t3-t4-feedback-1":
        raise InputError("replenish requires t3-t4-feedback-1")
    if feedback.get("simulated_t4") is not context["engineering_only"]:
        raise InputError("T4 feedback purpose must match the engineering or formal batch")
    if not context["engineering_only"]:
        source = feedback.get("source")
        if (not isinstance(source, dict) or source.get("producer") != "T4"
                or "simulation_note" in feedback or source.get("simulated_t4") is True):
            raise InputError("formal replenishment requires an external T4 selection record")
        require_text(source.get("review_record_ref"), "T4 review_record_ref")
    if "materials_digest" in feedback and feedback["materials_digest"] != context["materials_digest"]:
        raise InputError("T4 feedback refers to a different materials digest")
    directive = feedback.get("replenishment")
    if not isinstance(directive, dict) or set(directive) - _DIRECTIVE_FIELDS:
        raise InputError("feedback requires the documented replenishment object")
    groups = directive.get("groups", [])
    if not isinstance(groups, list):
        raise InputError("replenishment groups must be an ordered list")
    tendencies = {tendency.id: tendency for tendency in rules.tendencies}
    material_ids = {material.id for material in materials}
    seen_groups = set()
    for group in groups:
        if not isinstance(group, dict) or set(group) - _GROUP_FIELDS:
            raise InputError("invalid replenishment group fields")
        tendency_id = require_text(group.get("tendency_id"), "group tendency_id")
        tendency = tendencies.get(tendency_id)
        if tendency is None or group.get("tendency_version") != tendency.version:
            raise InputError(f"group {tendency_id} must reference a tendency and version in the bound rules")
        if tendency_id in seen_groups:
            raise InputError(f"replenishment repeats group {tendency_id}")
        seen_groups.add(tendency_id)
        if "missing_count" not in group and "requested_candidate_count" not in group:
            raise InputError("a replenishment group requires missing_count or requested_candidate_count")
        missing = require_count(group.get("missing_count", 0), "group missing_count")
        preferred = require_count(group.get("requested_candidate_count", missing), "group requested_candidate_count")
        if not preferred:
            raise InputError("a replenishment group requires a positive candidate request")
        if "reference_ids" not in group:
            continue
        references = group["reference_ids"]
        if not isinstance(references, list) or not references:
            raise InputError("group reference_ids must be a non-empty ordered list")
        references = [require_text(reference, "group reference_id") for reference in references]
        if len(set(references)) != len(references):
            raise InputError(f"group {tendency_id} repeats a reference")
        # T2 may bind a reference that is absent from this batch's material directory.
        allowed = tendency.references if tendency.references is not None else material_ids
        if set(references) - allowed:
            raise InputError(f"group {tendency_id} requests a reference outside the bound materials or T2 applicability")
    return directive


def _previous_contents(output, rows, context, purpose):
    contents = defaultdict(set)
    for row in rows:
        manifest = load_json(output / row["details"]["manifest"])
        expected = {"schema_version": HANDOFF_SCHEMA, "purpose": "batch_round", "rule_purpose": purpose,
                    "batch_id": context["batch_id"], "round_id": row["round_id"], "binding": context["binding"],
                    "engineering_only": context["engineering_only"], "materials_digest": context["materials_digest"]}
        if not isinstance(manifest, dict) or any(manifest.get(key) != value for key, value in expected.items()):
            raise InputError(f"round {row['round_id']} manifest does not match the batch, rules and materials")
        for candidate in manifest["candidates"]:
            original = candidate["original"]
            source = original.get("localization", {}).get("source_sha256", original["sha256"])
            identity = (source, candidate["tendency_id"], candidate["tendency"]["version"])
            contents[identity].add(candidate["candidate"]["content_sha256"])
    return contents


def _group_scope(group, matches, skipped, material_ids):
    tendency_id = group["tendency_id"]
    matches = [match for match in matches if match[1].id == tendency_id]
    skipped = [row for row in skipped if row["tendency_id"] == tendency_id]
    if "reference_ids" not in group:
        return matches, skipped
    priorities = {reference: index for index, reference in enumerate(group["reference_ids"])}
    scoped_matches = sorted((match for match in matches if match[0].id in priorities),
                            key=lambda match: priorities[match[0].id])
    scoped_skips = [row for row in skipped if row["material_id"] in priorities]
    scoped_skips.extend({"tendency_id": tendency_id, "material_id": reference, "reasons": ["reference_material_unavailable"]}
                        for reference in priorities if reference not in material_ids)
    return scoped_matches, scoped_skips


def _reasons(skips, runs):
    return sorted({reason for row in skips for reason in row["reasons"]} |
                  {run["reason"] for run in runs if "reason" in run})


def _generate(args, rules, materials_digest, materials, matches, skipped, plan, groups, methods, settings, contents, root):
    allocated = plan["allocated_candidate_count"]
    round_id = plan["round_id"]
    material_ids = {material.id for material in materials}
    tried = set()
    candidates, runs, relevant_skips, reports = [], [], [], []

    def search_scope(scope_matches, limit):
        scope_runs, scope_candidates = [], []
        for seed in args.seeds:
            for method in methods:
                for material, tendency, lesion in scope_matches:
                    if len(scope_candidates) == limit:
                        return scope_runs, scope_candidates
                    attempt = (material.id, tendency.id, lesion.id, method, seed)
                    if attempt in tried:
                        continue
                    tried.add(attempt)
                    source_contents = contents[(material.data.sha256, tendency.id, tendency.version)]
                    excluded = {(material.id, tendency.version, digest) for digest in source_contents}
                    quota = min(settings.top_k, limit - len(scope_candidates))
                    run, rows = run_search(
                        root, args.materials, rules, material, tendency, lesion, method=method, seed=seed,
                        settings=replace(settings, top_k=quota), batch_id=plan["batch_id"], round_id=round_id,
                        prior_candidates=excluded,
                    )
                    run["duplicate_candidates_excluded"] = run.pop("prior_round_duplicates_excluded", 0)
                    if run.get("reason") == "only_prior_round_candidates_returned":
                        run["reason"] = "only_duplicate_candidates_returned"
                    source_contents.update(row["candidate"]["content_sha256"] for row in rows)
                    scope_candidates.extend(rows)
                    scope_runs.append(run)
        return scope_runs, scope_candidates

    def process_scope(scope_matches, scope_skips, limit):
        scope_runs, scope_candidates = search_scope(scope_matches, limit)
        reasons = _reasons(scope_skips, scope_runs)
        if not limit:
            reasons = ["round_candidate_allocation_filled"]
        elif not scope_matches and not reasons:
            reasons = ["material_unavailable"]
        elif len(scope_candidates) < limit and not reasons:
            reasons = ["search_attempt_limit_reached"]
        candidates.extend(scope_candidates)
        runs.extend(scope_runs)
        if limit:
            relevant_skips.extend(scope_skips)
        return {"candidate_limit_for_scope": limit, "generated_candidate_count": len(scope_candidates),
                "function_evaluations": sum(run["evaluations"] for run in scope_runs), "reasons": reasons}

    # Requested groups get first use of the round's allocation. A reference list
    # also limits that tendency's sources when part of the request is ungrouped.
    grouped_ids = {group["tendency_id"] for group in groups}
    ungrouped_matches = [match for match in matches if match[1].id not in grouped_ids]
    ungrouped_skips = [row for row in skipped if row["tendency_id"] not in grouped_ids]
    preferred_total = 0
    for group in groups:
        preferred = group.get("requested_candidate_count", group.get("missing_count"))
        preferred_total += preferred
        scope_matches, scope_skips = _group_scope(group, matches, skipped, material_ids)
        limit = min(preferred, allocated - len(candidates))
        report = process_scope(scope_matches, scope_skips, limit)
        reports.append({**group, "requested_candidate_count": preferred, **report})
        if not limit:
            relevant_skips.append({"tendency_id": group["tendency_id"], "material_id": None,
                                   "reasons": report["reasons"]})
        ungrouped_matches.extend(scope_matches)
        ungrouped_skips.extend(scope_skips)

    ungrouped_limit = min(max(0, allocated - preferred_total), allocated - len(candidates))
    ungrouped = process_scope(ungrouped_matches, ungrouped_skips, ungrouped_limit) if ungrouped_limit else None
    # A skip may be reported both by a requested group and the ungrouped scope.
    unique_skips = list({(row["tendency_id"], row["material_id"]): row for row in relevant_skips}.values())
    evaluations = sum(run["evaluations"] for run in runs)
    attempted_sources = {(run["material_id"], run["tendency_id"], run["lesion_id"]) for run in runs}
    material_available = bool(evaluations) or any((material.id, tendency.id, lesion.id) not in attempted_sources
                                                  for material, tendency, lesion in matches)
    result_reason = None
    if not evaluations:
        result_reason = "requested_material_unavailable" if material_available else "material_unavailable"
    elif len(candidates) < allocated:
        result_reason = "candidate_outputs_below_allocation" if candidates else "search_exhausted_without_candidate"
    allocation_reason = "candidate_limit_reached" if allocated < plan["requested_candidate_count"] else None
    report = {**plan, "groups": reports, "ungrouped": ungrouped,
              "generated_candidate_count": len(candidates), "function_evaluations": evaluations,
              "unfilled_candidate_allocation": allocated - len(candidates), "allocation_reason": allocation_reason,
              "result_reason": result_reason, "batch_material_available": material_available}
    manifest = handoff(rules, materials_digest, purpose="batch_round", runs=runs, candidates=candidates,
                       skipped=unique_skips, batch_id=plan["batch_id"], round_id=round_id)
    manifest.update({"replenishment": report, "round_number": plan["round_number"],
                     "requested_candidate_count": plan["requested_candidate_count"],
                     "allocated_candidate_count": allocated})
    return manifest, material_available


def replenish(args):
    from .__main__ import _archive_rules, _batch_status, _generation_settings, _inputs, _publish_batch_status, _record_localization

    context = load_json(args.out / "batch-context.json")
    ledger_path = args.out / "ledger.sqlite"
    if not isinstance(context, dict) or not ledger_path.is_file():
        raise InputError("replenish requires an existing batch ledger and context")
    rules, materials_digest, materials, matches, skipped = _inputs(args)
    methods, settings = _generation_settings(args, rules)
    feedback = load_json(args.input)
    directive = _validate_feedback(feedback, context, rules, materials)
    groups = directive.get("groups", [])
    preferred_total = sum(group.get("requested_candidate_count", group.get("missing_count")) for group in groups)
    requested = require_count(directive.get("requested_candidate_count", directive.get("missing_count")),
                              "replenishment candidate request")
    # The default request includes explicit group requests, which are at most preferred_total.
    validate_dispatch_materials(materials, rules, matches, groups=groups, include_ungrouped=requested > preferred_total)
    expected = {"binding": rules.binding, "target_count": rules.target_count, "candidate_limit": rules.candidate_limit,
                "materials_digest": materials_digest, "engineering_only": rules.engineering_only,
                "tendency_ids": [tendency.id for tendency in rules.tendencies]}
    if any(context.get(key) != value for key, value in expected.items()):
        raise InputError("replenishment rules or materials differ from the persisted batch context")
    if not 1 <= len(args.seeds) <= _MAX_SEEDS or len(set(args.seeds)) != len(args.seeds):
        raise InputError(f"replenish requires one to {_MAX_SEEDS} distinct seeds")
    for seed in args.seeds:
        require_count(seed, "replenishment seed")
    if len(set(methods)) != len(methods):
        raise InputError("replenish search methods must be distinct")
    round_id = require_text(directive.get("round_id"), "replenishment round_id")
    relative = Path("rounds") / canonical_digest(round_id)[:24] / "manifest.json"
    root = args.out / relative.parent
    request = {"methods": methods, "seeds": args.seeds, "settings": asdict(settings), "rule_purpose": rules.purpose}

    def generate(plan, status):
        contents = _previous_contents(args.out, _batch_status(status, args.out)["rounds"], context, rules.purpose)
        plan = {**plan, "batch_id": context["batch_id"], "round_id": round_id}
        rule_source = _archive_rules(root, rules)
        manifest, available = _generate(args, rules, materials_digest, materials, matches, skipped, plan,
                                        groups, methods, settings, contents, root)
        manifest["rule_source"] = rule_source
        manifest["replenishment"]["search"] = request
        _record_localization(manifest, materials, None)
        write_json(args.out / relative, manifest)
        return {"candidates": manifest["candidates"], "material_available": available,
                "details": {"manifest": str(relative), "manifest_sha256": file_digest(args.out / relative),
                            "tendencies": manifest["tendencies"], "replenishment": manifest["replenishment"]}}

    ledger = BatchLedger(ledger_path, context=context)
    _batch_status(ledger.status(), args.out)
    record = ledger.run_replenishment(feedback, request=request, generate=generate)
    _publish_batch_status(ledger, args.out)
    if "details" in record:
        print(args.out / relative)
    print(args.out / "status.json")
