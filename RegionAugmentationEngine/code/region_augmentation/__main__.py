"""Command-line entry points for single-slice trials, comparisons and batch rounds."""

from argparse import ArgumentParser
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path
import sys

from .io import InputError, canonical_digest, file_digest, load_json, require_text, write_bytes, write_json
from .localization import archive_localized_source, resolve_localizations
from .materials import UNANNOTATED_KIND, load_materials, unannotated_material, validate_dispatch_materials
from .pipeline import METHODS, Settings, comparison_summary, handoff, run_search, select_matches
from .rules import load_example_rules, load_t2_rules, read_t2
from .verify import verify_handoff


def _settings(args, dispatch_settings=None):
    geometry = {}
    for option, field in (("controls", "n_controls"), ("max_displacement_px", "max_displacement_px"),
                          ("margin_px", "margin_px")):
        value = getattr(args, option)
        if dispatch_settings is not None:
            tested = dispatch_settings[field]
            if value is not None and value != tested:
                raise InputError(f"T2 dispatch scope requires --{option.replace('_', '-')} {tested}")
            value = tested
        if value is not None:
            geometry[field] = value
    return Settings(budget=args.budget, population_size=args.population, alpha=args.alpha, top_k=args.top_k,
                    **geometry)


def _generation_settings(args, rule_set):
    scope = rule_set.dispatch_scope
    default_method = scope["method"] if scope is not None else "hybrid"
    methods = getattr(args, "methods", None) or [args.method or default_method]
    if scope is not None and methods != [default_method]:
        raise InputError(f"T2 dispatch scope requires the tested search method {default_method}")
    return methods, _settings(args, scope["settings"] if scope is not None else None)


def _rules(args):
    if args.example_rules is not None:
        if args.expected_binding is not None or args.t2_purpose is not None:
            raise InputError("T2 purpose and expected version binding require a T2 handoff")
        return load_example_rules(args.example_rules)
    expected = load_json(args.expected_binding) if args.expected_binding else None
    return load_t2_rules(args.t2_handoff, purpose=args.t2_purpose or "dispatch", expected_binding=expected)


def _archive_rules(root, rule_set):
    raw = rule_set.source_path.read_bytes()
    filename = f"rules/{rule_set.purpose}-{sha256(raw).hexdigest()}.json"
    archive = root / filename
    write_bytes(archive, raw)
    if rule_set.purpose == "engineering_example":
        if load_example_rules(archive).binding != rule_set.binding:
            raise InputError("the engineering rules changed during this run")
    else:
        read_t2(archive, purpose=rule_set.purpose, expected_binding=rule_set.binding)
    return {"path": filename, "sha256": file_digest(archive)}


def _inputs(args, *, trial=False):
    rule_set = _rules(args)
    if trial and rule_set.purpose == "dispatch":
        raise InputError("formal T2 dispatch must use batch with a persistent candidate limit")
    materials, materials_digest = load_materials(args.materials, allow_missing_spacing=True)
    materials, materials_digest = resolve_localizations(
        materials, materials_digest, purpose=rule_set.purpose, tendencies=rule_set.tendencies, path=args.localization_approval,
        expected_sha256=args.localization_approval_sha256,
    )
    matches, skipped = select_matches(materials, rule_set, reference_id=args.reference_id, tendency_id=args.tendency_id,
                                      lesion_id=args.lesion_id)
    return rule_set, materials_digest, materials, matches, skipped


def _trial(args):
    rule_set, materials_digest, materials, matches, skipped = _inputs(args, trial=True)
    settings = _settings(args)
    if args.command == "single" and len({(material.id, tendency.id) for material, tendency, _ in matches}) > 1:
        raise InputError("single requires exactly one matching material and tendency; provide --reference-id or --tendency-id")
    comparisons = args.command == "compare"
    methods = METHODS if comparisons else (args.method,)
    seeds = args.seeds if comparisons else [args.seed]
    if len(set(seeds)) != len(seeds) or min(seeds) < 0:
        raise InputError("experiment seeds must be distinct non-negative integers")
    runs, candidates = [], []
    rule_source = _archive_rules(args.out, rule_set)
    for material, tendency, lesion in matches:
        for method in methods:
            for seed in seeds:
                run, rows = run_search(args.out, args.materials, rule_set, material, tendency, lesion,
                                       method=method, seed=seed, settings=settings)
                runs.append(run)
                candidates.extend(rows)
    purpose = "independent_method_comparison" if comparisons else "standalone_trial"
    manifest = handoff(rule_set, materials_digest, purpose=purpose, runs=runs, candidates=candidates, skipped=skipped)
    manifest["rule_source"] = rule_source
    _record_localization(manifest, materials, args.reference_id)
    manifest["trial_settings"] = {"methods": list(methods), "seeds": seeds, "settings": asdict(settings),
                                  "uses_batch_candidate_quota": False}
    if comparisons:
        manifest["comparisons"] = comparison_summary(runs, candidates)
    destination = args.out / "manifest.json"
    write_json(destination, manifest)
    print(destination)


def _preflight(args):
    rules = load_t2_rules(args.t2_handoff, purpose="preflight",
                          expected_binding=load_json(args.expected_binding) if args.expected_binding else None)
    t4 = read_t2(args.t2_handoff, consumer="T4", purpose="preflight", expected_binding=rules.binding)
    report = {
        "schema_version": "t3-t2-preflight-1", "engineering_only": True,
        "official_reader_consumers": ["T3", "T4"], "binding": rules.binding,
        "generation_ready": t4["generationReady"], "model_valid": t4["modelValid"],
        "t2_capability_status": t4["capabilityStatus"], "diagnostics": t4["diagnostics"],
        "target_count": rules.target_count, "candidate_limit": rules.candidate_limit,
        "tendencies": [{**tendency.handoff(), "blocking_reasons": list(tendency.blocked),
                        "candidate_diameter_interval_mm": tendency.interval_mm} for tendency in rules.tendencies],
    }
    write_json(args.out, report)
    print(args.out)


def _batch_status(status, path):
    selected = status["selected_pair_count_by_tendency"]
    tendencies = {tendency_id: {"tendency_id": tendency_id, "candidate_count": 0, "reasons": [],
                                "selected_pair_count": selected.get(tendency_id, 0)}
                  for tendency_id in status["tendency_ids"]}
    for row in status["rounds"]:
        details = row["details"]
        if not (path / details["manifest"]).is_file() or file_digest(path / details["manifest"]) != details["manifest_sha256"]:
            raise InputError(f"round {row['round_id']} has a missing or changed manifest")
        for item in details["tendencies"]:
            tally = tendencies[item["tendency_id"]]
            tally["candidate_count"] += item["candidate_count"]
            tally["reasons"] = sorted(set(tally["reasons"] + item["reasons"] + item["zero_result_reasons"]))
            if "tendency" in item:
                tally["tendency"] = item["tendency"]
    for tally in tendencies.values():
        tally["zero_result_reasons"] = (tally["reasons"] or ["no_round_generated"]) if not tally["candidate_count"] else []
        if tally["candidate_count"]:
            tally.pop("tendency", None)
    batch_totals = {key: value for key, value in status.items() if key != "selected_pair_count_by_tendency"}
    return {**batch_totals, "tendencies": list(tendencies.values()), "final": status["stop_reason"] in
            ("target_reached", "candidate_limit_reached", "material_unavailable")}


def _publish_batch_status(ledger, path):
    ledger.publish_status(lambda status: write_json(path / "status.json", _batch_status(status, path)))


def _record_localization(manifest, materials, reference_id):
    localization = [{"material_id": material.id, **material.localization} for material in materials
                    if material.localization is not None and reference_id in (None, material.id)]
    if localization:
        manifest["automatic_localization"] = localization


def _batch(args):
    from .ledger import BatchLedger

    rules, materials_digest, materials, matches, skipped = _inputs(args)
    (method,), settings = _generation_settings(args, rules)
    validate_dispatch_materials(materials, rules, matches, reference_id=args.reference_id, tendency_id=args.tendency_id,
                                lesion_id=args.lesion_id, require_covered_material=True)
    if args.seed < 0 or args.count < 1:
        raise InputError("round seed must be non-negative and the requested candidate count must be positive")
    context = {
        "batch_id": args.batch_id, "binding": rules.binding, "target_count": rules.target_count,
        "candidate_limit": rules.candidate_limit, "materials_digest": materials_digest,
        "engineering_only": rules.engineering_only, "tendency_ids": [tendency.id for tendency in rules.tendencies],
    }
    args.out.mkdir(parents=True, exist_ok=True)
    request = {"method": method, "seed": args.seed, "settings": asdict(settings), "reference_id": args.reference_id,
               "tendency_id": args.tendency_id, "lesion_id": args.lesion_id, "rule_purpose": rules.purpose}
    relative = Path("rounds") / canonical_digest(args.round_id)[:24] / "manifest.json"
    root = args.out / relative.parent
    available_matches, _ = select_matches(materials, rules)

    def generate(allocated):
        rule_source = _archive_rules(root, rules)
        candidates, runs = [], []
        prior_candidates = set()
        for earlier in _batch_status(ledger.status(), args.out)["rounds"]:
            prior = load_json(args.out / earlier["details"]["manifest"])
            prior_candidates.update((candidate["material_id"], candidate["tendency"]["version"],
                                     candidate["candidate"]["content_sha256"]) for candidate in prior["candidates"])
        for index, (material, tendency, lesion) in enumerate(matches):
            remaining = allocated - len(candidates)
            if not remaining:
                break
            left = len(matches) - index
            quota = min(settings.top_k, (remaining + left - 1) // left)
            run, rows = run_search(root, args.materials, rules, material, tendency, lesion, method=method, seed=args.seed,
                                   settings=replace(settings, top_k=quota), batch_id=args.batch_id, round_id=args.round_id,
                                   prior_candidates=prior_candidates)
            candidates.extend(rows)
            runs.append(run)
        manifest = handoff(rules, materials_digest, purpose="batch_round", runs=runs, candidates=candidates, skipped=skipped,
                           batch_id=args.batch_id, round_id=args.round_id)
        manifest.update({"rule_source": rule_source, "requested_candidate_count": args.count, "allocated_candidate_count": allocated})
        _record_localization(manifest, materials, args.reference_id)
        write_json(root / "manifest.json", manifest)
        material_available = len(runs) < len(available_matches) or any(run["evaluations"] for run in runs)
        return {"candidates": candidates, "material_available": material_available,
                "details": {"manifest": str(relative), "manifest_sha256": file_digest(root / "manifest.json"),
                            "tendencies": manifest["tendencies"]}}

    ledger = BatchLedger(args.out / "ledger.sqlite", context=context)
    write_json(args.out / "batch-context.json", context)
    record = ledger.run_round(args.round_id, request=request, requested_count=args.count, generate=generate)
    if record.get("details", {}).get("manifest"):
        if not (args.out / relative).is_file() or file_digest(args.out / relative) != record["details"]["manifest_sha256"]:
            raise InputError("the committed round manifest is missing or has changed")
        print(args.out / relative)
    _publish_batch_status(ledger, args.out)


def _ledger_command(args):
    from .ledger import BatchLedger

    context = load_json(args.out / "batch-context.json")
    ledger = BatchLedger(args.out / "ledger.sqlite", context=context)
    if args.command == "feedback":
        feedback = load_json(args.input)
        if not isinstance(feedback, dict) or feedback.get("simulated_t4") is not context["engineering_only"]:
            raise InputError("T4 feedback purpose must match the engineering or formal batch")
        if feedback.get("round_id") != args.round_id:
            raise InputError("feedback is bound to a different round")
        if not context["engineering_only"]:
            origin = feedback.get("source")
            if feedback.get("schema_version") != "t3-t4-feedback-1" or not isinstance(origin, dict) or origin.get("producer") != "T4":
                raise InputError("formal feedback requires an external T4 selection record")
            require_text(origin.get("review_record_ref"), "T4 review_record_ref")
        _batch_status(ledger.status(), args.out)
        ledger.record_feedback(args.round_id, feedback)
    destination = args.out / "status.json"
    _publish_batch_status(ledger, args.out)
    print(destination)


def _verify(args):
    if args.feedback_out is not None and args.feedback_out.resolve() == args.out.resolve():
        raise InputError("readback report and feedback need different output paths")
    report = verify_handoff(args.manifest, include_feedback=args.feedback_out is not None)
    write_json(args.out, report)
    if args.feedback_out is not None:
        write_json(args.feedback_out, report["feedback"])
    print(args.out)
    if any(not row["matches_generation_record"] or row["passes_numeric_rules"] is False or not row["spatial_checks_pass"]
           for row in report["assessments"]):
        return 1
    return 0


def _capability(args):
    from .capability import capability_report

    expected = load_json(args.expected_binding) if args.expected_binding else None
    report = capability_report(
        args.t2_handoff, args.materials, args.out, purpose=args.t2_purpose or "review", expected_binding=expected,
        reference_id=args.reference_id, tendency_id=args.tendency_id, lesion_id=args.lesion_id, method=args.method,
        seed=args.seed, settings=_settings(args), localization_approval=args.localization_approval,
        localization_approval_sha256=args.localization_approval_sha256,
    )
    print(report)


def _localize(args):
    if args.materials is not None:
        if any(value is not None for value in (args.material_id, args.source_id, args.dataset, args.cancer_type)):
            raise InputError("bare-slice metadata options require --slice")
        materials, digest = load_materials(args.materials, allow_missing_spacing=True)
    else:
        materials, digest = unannotated_material(
            args.slice, material_id=args.material_id, source_id=require_text(args.source_id, "--source-id"),
            dataset=require_text(args.dataset, "--dataset"), cancer_type=require_text(args.cancer_type, "--cancer-type"),
            modality=args.modality, scope=args.scope,
        )
    materials, digest = resolve_localizations(materials, digest, purpose=args.purpose, path=args.localization_approval,
                                              expected_sha256=args.localization_approval_sha256)
    records = []
    for material in materials:
        if material.record["material_kind"] != UNANNOTATED_KIND:
            continue
        row = {"material_id": material.id, **material.localization}
        if row["status"] == "localized":
            source, evidence = archive_localized_source(args.out, args.materials or args.slice, material)
            row.update(evidence)
            row["localized_slice"] = source
            row["lesions"] = [{"id": lesion.id, "label": lesion.label} for lesion in material.lesions]
        records.append(row)
    if not records:
        raise InputError("localize requires at least one unannotated source slice")
    destination = args.out / "manifest.json"
    write_json(destination, {"schema_version": "t3-localization-source-handoff-1", "purpose": args.purpose,
                             "materials_digest": digest, "automatic_localization": records, "candidate_count": 0})
    print(destination)


def _add_localization_options(parser):
    parser.add_argument("--localization-approval", type=Path)
    parser.add_argument("--localization-approval-sha256")


def _add_search_options(parser, *, budget=60, population=10, top_k=3):
    parser.add_argument("--budget", type=int, default=budget)
    parser.add_argument("--population", type=int, default=population)
    parser.add_argument("--alpha", type=float, help="override the one-pixel initial microscale radius")
    parser.add_argument("--top-k", type=int, default=top_k)
    parser.add_argument("--controls", type=int)
    parser.add_argument("--max-displacement-px", type=int)
    parser.add_argument("--margin-px", type=int)


def _add_generation_options(parser, *, include_filters=True):
    parser.add_argument("--materials", type=Path, required=True)
    _add_localization_options(parser)
    rule_source = parser.add_mutually_exclusive_group(required=True)
    rule_source.add_argument("--example-rules", type=Path)
    rule_source.add_argument("--t2-handoff", type=Path)
    parser.add_argument("--t2-purpose", choices=("dispatch", "preflight"))
    parser.add_argument("--expected-binding", type=Path)
    if include_filters:
        parser.add_argument("--reference-id")
        parser.add_argument("--lesion-id")
        parser.add_argument("--tendency-id")
    else:
        parser.set_defaults(reference_id=None, lesion_id=None, tendency_id=None)
    parser.add_argument("--out", type=Path, required=True)
    _add_search_options(parser)


def main(argv=None):
    parser = ArgumentParser(prog="python -m region_augmentation")
    commands = parser.add_subparsers(dest="command", required=True)
    single = commands.add_parser("single", help="run one material and tendency as a standalone trial")
    compare = commands.add_parser("compare", help="run all methods separately under equal evaluation budgets")
    batch = commands.add_parser("batch", help="generate one version-bound round under a persistent cumulative quota")
    for command in (single, compare, batch):
        _add_generation_options(command)
    single.add_argument("--method", choices=METHODS, default="hybrid")
    batch.add_argument("--method", choices=METHODS)
    for command in (single, batch):
        command.add_argument("--seed", type=int, default=11)
    compare.add_argument("--seeds", type=int, nargs="+", default=[11, 23, 37])
    batch.add_argument("--batch-id", required=True)
    batch.add_argument("--round-id", required=True)
    batch.add_argument("--count", type=int, required=True)
    replenish = commands.add_parser("replenish", help="record T4 feedback and generate the next constrained batch round")
    _add_generation_options(replenish, include_filters=False)
    replenish.add_argument("--input", type=Path, required=True)
    replenishment_methods = replenish.add_mutually_exclusive_group()
    replenishment_methods.add_argument("--method", choices=METHODS)
    replenishment_methods.add_argument("--methods", nargs="+", choices=METHODS)
    replenish.add_argument("--seeds", type=int, nargs="+", default=[11, 23, 37])
    localize = commands.add_parser("localize", help="prepare a model-bound annotation reference from unannotated CT")
    localization_input = localize.add_mutually_exclusive_group(required=True)
    localization_input.add_argument("--materials", type=Path)
    localization_input.add_argument("--slice", type=Path)
    localize.add_argument("--material-id")
    localize.add_argument("--source-id")
    localize.add_argument("--dataset")
    localize.add_argument("--cancer-type")
    localize.add_argument("--modality", default="CT")
    localize.add_argument("--scope", default="single_axial_slice")
    localize.add_argument("--purpose", choices=("engineering_example", "dispatch"), default="engineering_example")
    localize.add_argument("--out", type=Path, required=True)
    _add_localization_options(localize)
    verify = commands.add_parser("verify", help="independently measure and check handoff artifacts")
    verify.add_argument("--manifest", type=Path, required=True)
    verify.add_argument("--out", type=Path, required=True)
    verify.add_argument("--feedback-out", type=Path)
    preflight = commands.add_parser("preflight", help="read an engineering handoff with the T2 workbench reader as T3 and T4")
    preflight.add_argument("--t2-handoff", type=Path, required=True)
    preflight.add_argument("--expected-binding", type=Path)
    preflight.add_argument("--out", type=Path, required=True)
    capability = commands.add_parser("capability", help="measure T3 capabilities for a T2 review or preflight handoff")
    capability.add_argument("--t2-handoff", type=Path, required=True)
    capability.add_argument("--t2-purpose", choices=("review", "preflight"), default="review")
    capability.add_argument("--materials", type=Path, required=True)
    capability.add_argument("--expected-binding", type=Path)
    capability.add_argument("--reference-id")
    capability.add_argument("--tendency-id")
    capability.add_argument("--lesion-id")
    capability.add_argument("--out", type=Path, required=True)
    capability.add_argument("--method", choices=METHODS, default="mscea")
    capability.add_argument("--seed", type=int, default=11)
    _add_localization_options(capability)
    _add_search_options(capability, budget=12, population=6, top_k=1)
    feedback = commands.add_parser("feedback", help="record purpose-matched T4 selections for a round")
    feedback.add_argument("--input", type=Path, required=True)
    feedback.add_argument("--out", type=Path, required=True)
    feedback.add_argument("--round-id", required=True)
    status = commands.add_parser("status", help="write the current persistent batch totals")
    status.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "replenish":
        from .replenish import replenish as action
    else:
        action = {"single": _trial, "compare": _trial, "batch": _batch, "verify": _verify, "preflight": _preflight,
                  "capability": _capability, "localize": _localize,
                  "feedback": _ledger_command, "status": _ledger_command}[args.command]
    try:
        return action(args) or 0
    except (OSError, ValueError) as error:
        print(f"T3: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
