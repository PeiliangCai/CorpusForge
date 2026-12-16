"""Run a version-bound T3 batch and publish the pairs actually selected by T4."""

from collections import Counter
import fcntl
from hashlib import file_digest
from pathlib import Path

if __package__:
    from .check_delivery import T3, T4, check_delivery, read_delivery, require, upstream
else:
    from check_delivery import T3, T4, check_delivery, read_delivery, require, upstream

from dataset_curation.captions import resolve_caption_format
from region_augmentation.io import canonical_digest, load_json, require_count, require_text, write_json
from region_augmentation.localization import resolve_localizations
from region_augmentation.materials import load_materials
from region_augmentation.rules import read_t2


def _sha256(path):
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def _match(record, expected, name):
    require(isinstance(record, dict), f"{name} must be an object")
    for field, value in expected.items():
        require(record.get(field) == value, f"{name} differs on {field}")


def _save(path, value):
    if path.exists():
        require(load_json(path) == value, f"existing batch evidence differs: {path.name}")
    else:
        write_json(path, value)


def _t3_status(path, context):
    require((path.parent / "ledger.sqlite").is_file(), "T3 status has no corresponding ledger")
    status = load_json(path)
    _match(status, context, "T3 ledger status")
    rounds = status["rounds"]
    ids = [row["round_id"] for row in rounds]
    require(len(ids) == len(set(ids))
            and [row["round_number"] for row in rounds] == list(range(1, len(rounds) + 1)),
            "T3 ledger has nonconsecutive or repeated rounds")
    _match(status, {
        "generated_candidate_count": sum(row["generated_candidate_count"] for row in rounds),
        "selected_count": sum(row["selected_count"] for row in rounds),
        "remaining_candidate_limit": context["candidate_limit"] - status["generated_candidate_count"],
        "missing_count": context["target_count"] - status["selected_count"],
    }, "T3 ledger totals")
    return status


def _manifest(t3, row, context, dispatch_sha, scope):
    path = (t3 / row["details"]["manifest"]).resolve()
    require(path.is_relative_to(t3) and _sha256(path) == row["details"]["manifest_sha256"],
            f"T3 round {row['round_id']} has a missing or changed manifest")
    manifest = load_json(path)
    _match(manifest, {
        "schema_version": "t3-candidate-handoff-1", "purpose": "batch_round", "rule_purpose": "dispatch",
        "task_id": context["binding"]["task_id"], "binding": context["binding"],
        "batch_id": context["batch_id"], "round_id": row["round_id"], "engineering_only": False,
        "materials_digest": context["materials_digest"], "target_count": context["target_count"],
        "cumulative_batch_candidate_limit": context["candidate_limit"],
        "candidate_count": row["generated_candidate_count"],
    }, "T3 round manifest")
    _match(manifest["rule_source"], {"sha256": dispatch_sha}, "T3 archived dispatch")
    geometry = {key: scope["settings"][key] for key in ("n_controls", "max_displacement_px", "margin_px", "alpha")}
    for run in manifest["runs"]:
        _match(run, {"method": scope["method"]}, "T3 generation run")
        _match(run["parameters"], geometry, "T3 tested geometry")
    return path


def _publication(out, rounds, manifest, t3_status_path, context, dispatch_sha):
    row = rounds[-1]
    directory = out / "t4" / f"round-{row['round_number']}"
    screening_path = directory / "screening.json"
    args = ("--manifest", manifest, "--t3-status", t3_status_path)
    if not screening_path.exists():
        upstream(T4, "dataset_curation", "screen", *args, "--out", screening_path)
    screened = load_json(screening_path)
    _match(screened, {
        **context, "task_id": context["binding"]["task_id"], "round_id": row["round_id"],
        "round_number": row["round_number"], "manifest_sha256": row["details"]["manifest_sha256"],
        "candidate_count": row["generated_candidate_count"], "mode": "formal", "review_binding": context["binding"],
    }, "T4 screening report")
    _match(screened["rule_source"], {"sha256": dispatch_sha}, "T4 screening dispatch")

    archive = directory / "delivery.zip"
    receipt_path = directory / "feedback.json"
    ledger = out / "t4" / "ledger.sqlite"
    if archive.exists():
        require(ledger.is_file(), "T4 publication has no corresponding screening ledger")
    published = read_delivery(archive) if archive.exists() else None
    if published is None or (published["feedback"] is not None and not receipt_path.exists()):
        path = upstream(T4, "dataset_curation", "curate", *args, "--state", ledger, "--out", directory)
        require(Path(path).resolve() == archive, "T4 returned a different publication")
        published = read_delivery(archive)

    summary = published["summary"]
    _match(summary, {
        **context, "task_id": context["binding"]["task_id"], "round_id": row["round_id"],
        "round_number": row["round_number"], "review_binding": context["binding"],
        "generated_candidate_count": sum(item["generated_candidate_count"] for item in rounds),
        "round_candidate_count": row["generated_candidate_count"],
        "selected_count": len(published["pairs"]),
        "missing_count": context["target_count"] - len(published["pairs"]),
    }, "T4 publication summary")
    require(summary["review_only_reason"] is None, "T4 publication cannot feed the active generation ledger")
    for recorded, t3_round in zip(published["reviews"]["rounds"], rounds, strict=True):
        _match(recorded, {"round_id": t3_round["round_id"], "round_number": t3_round["round_number"],
                          "review_binding": context["binding"]}, "T4 archived review")
        _match(recorded["source"]["t3_manifest"], {"sha256": t3_round["details"]["manifest_sha256"]},
               "T4 archived T3 manifest")
        _match(recorded["source"]["rule_source"], {"sha256": dispatch_sha}, "T4 archived T2 dispatch")

    reviewed = published["reviews"]["rounds"][-1]["reviews"]
    screening_fields = ("candidate_id", "status", "reasons", "facts", "observations")
    require([{field: review[field] for field in screening_fields} for review in reviewed]
            == [{field: review[field] for field in screening_fields} for review in screened["reviews"]],
            "T4 archived screening differs from the original report")
    require(published["rule_feedback"] == screened["rule_feedback"],
            "T4 archived rule feedback differs from the original report")
    sent = published["feedback"]
    if sent is not None:
        _verify_receipt(published, reviewed, receipt_path, summary, row["details"]["manifest_sha256"])
    else:
        require(not receipt_path.exists(), "unrecognized T4 selection receipt next to the publication")
    return archive, screening_path, receipt_path if sent is not None else None, published


def _verify_receipt(published, reviewed, path, summary, manifest_sha):
    receipt = load_json(path)
    require(receipt == published["feedback"], "T4 selection receipt differs from the archived receipt")
    selected = sorted(({"candidate_id": pair["candidate_id"], "pair_id": pair["pair_id"]}
                       for pair in published["pairs"] if pair["round_id"] == summary["round_id"]),
                      key=lambda item: item["candidate_id"])
    require(len(selected) == summary["round_selected_count"], "T4 receipt has an inconsistent selection count")
    require(selected == sorted(({"candidate_id": row["candidate_id"], "pair_id": row["pair_id"]}
                                for row in reviewed if row["selected"] and row["status"] == "passed"),
                               key=lambda item: item["candidate_id"]),
            "T4 selected pairs differ from the candidate screen decisions")
    _match(receipt, {
        **{key: summary[key] for key in ("binding", "batch_id", "round_id", "materials_digest")},
        "schema_version": "t3-t4-feedback-1", "simulated_t4": False, "selected": selected,
        "source": {"producer": "T4", "review_record_ref": "deliverable/reviews.json",
                   "bundle_review_record_ref": "reviews.json"},
    }, "T4 selection receipt")
    require(_sha256(path.parent / "deliverable" / "reviews.json")
            == published["manifest"]["files"]["reviews.json"]["sha256"],
            "T4 receipt does not point to the verified screening decisions")
    if (directive := receipt.get("replenishment")) is not None:
        _match(directive, {
            "round_id": f"t4-supplement-{summary['round_number'] + 1}",
            "round_number": summary["round_number"] + 1, "missing_count": summary["missing_count"],
            "parent_manifest_sha256": manifest_sha,
        }, "T4 supplement request")
        require(0 < directive["requested_candidate_count"] <= summary["remaining_candidate_limit"],
                "T4 requested a supplement outside the remaining candidate limit")


def _outcome(summary):
    distribution = {row["status"] for row in summary["distribution"]}
    if summary["rule_review_required"]:
        return "rule_gap", "rule_review_required"
    if summary["missing_count"] == 0:
        if "pending_review" in distribution:
            return "pending_review", "distribution_pending_review"
        if distribution - {"met"}:
            return "partial_delivery", "distribution_unmet"
        return "delivered", "target_reached"
    if summary["screening_statuses"].get("pending_review"):
        return "pending_review", "independent_review_required"
    if summary["remaining_candidate_limit"] == 0:
        return "candidate_limit_reached", "candidate_limit_reached"
    short = "partial_delivery" if summary["selected_count"] else "no_candidates"
    if summary["batch_material_available"] is False or summary["t3_generation_result_reason"] == "requested_material_unavailable":
        return (short if summary["selected_count"] else "material_unavailable"), "material_unavailable"
    if summary["round_number"] > 1 and not summary["round_candidate_count"]:
        return short, "search_exhausted_without_new_candidate"
    return None


def _hold_receipt(outcome):
    status, reason = outcome
    # These stops leave the active review open for new T2 rules or real observations.
    return status == "rule_gap" or reason == "independent_review_required"


def _result(context, summary, outcome, *, archive=None, check=None, evidence=(), feedback=(), medical_review=None):
    status, reason = outcome
    selected = summary["selected_count"]
    return {
        "schema_version": "t5-task-batch-result-1", "batch_id": context["batch_id"], "binding": context["binding"],
        "status": status, "stop_reason": reason, "qualified_pairs": selected, "rounds": len(evidence),
        "counts": {key: summary[key] for key in ("target_count", "candidate_limit", "generated_candidate_count",
                                                 "selected_count", "missing_count", "remaining_candidate_limit")},
        "delivery_status": "complete" if status == "delivered" else ("partial" if selected else "none"),
        "delivery_zip": archive if selected else None, "evidence_zip": archive, "delivery_check": check,
        "distribution": summary.get("distribution", []),
        "round_evidence": list(evidence), "t4_report": evidence[-1]["t4_report"] if evidence else None,
        "feedback": list(feedback), "t2_request": next((item["t2_request"] for item in feedback if item["t2_request"]), None),
        "medical_review": medical_review, "summary": summary,
    }


def _finish(out, context, authority, dispatch_sha, t3_status, archive, published, evidence, outcome, fresh):
    def relative(path):
        return path.relative_to(out).as_posix()

    summary = published["summary"]
    proof = check_delivery(archive)
    totals = ("generated_candidate_count", "selected_count", "missing_count", "remaining_candidate_limit")
    _match(proof, {**{key: summary[key] for key in totals}, "binding": context["binding"],
                   "engineering_only": False, "batch_id": context["batch_id"]}, "T5 ZIP readback")
    paused = _hold_receipt(outcome)
    for record, row, verified in zip(evidence, t3_status["rounds"], proof["rounds"], strict=True):
        record["t3_feedback_received"] = row["feedback_received"]
        if record["t3_feedback_received"]:
            require(row["selected_count"] == verified["selected_count"] and not row["duplicate_pair_count"],
                    "T3 accepted counts differ from the actual T4 selection")
        else:
            require(paused and row["round_id"] == summary["round_id"], "a T4 selection is unacknowledged")
    if not paused:
        _match(t3_status, {key: summary[key] for key in totals}, "final T3/T4 batch totals")

    feedback = [{**item, "screening_report": evidence[-1]["t4_report"]} for item in published["rule_feedback"]]
    medical_review = None
    if outcome[1] == "independent_review_required":
        medical_review = {
            "observations_schema": "t4-independent-observations-1",
            "entry_point": "python3 -m dataset_curation curate",
            "manifest": evidence[-1]["t3_manifest"], "previous_report": evidence[-1]["t4_report"],
            "t3_status": "t3/status.json", "state": "t4/ledger.sqlite",
            "out": str(Path(evidence[-1]["t4_report"]).parent), "observations": "additional independent observations",
        }
    tendencies = {tendency["id"]: tendency for record in proof["rounds"] for tendency in record["tendencies"]}
    selected_tendencies = {pair["tendency_id"] for pair in published["pairs"]}
    selected_sources = [
        {"tendency_id": key, "tendency_version": tendencies[key]["version"],
         "original_text": tendencies[key]["original_text"], "source_type": tendencies[key]["source"]["sourceType"],
         "source_reference": tendencies[key]["source"]["sourceRef"]}
        for key in sorted(selected_tendencies)
    ]
    audit = {
        **proof, "archive": relative(archive), "archive_sha256": _sha256(archive),
        "t2_dispatch": {
            "sha256": dispatch_sha, "binding": context["binding"], "scope": authority["dispatchScope"],
            "capability_report_sha256": authority["capabilityEvidence"]["sha256"],
            "capability_review_sha256": authority["capabilityEvidence"]["source_sha256"],
            "zip_member": proof["rounds"][0]["source"]["rule_source"]["path"],
            "selected_tendency_sources": selected_sources,
            "background": authority["snapshot"].get("background", []),
        },
    }
    fresh()
    _save(out / "delivery-check.json", audit)
    return _result(context, summary, outcome, archive=relative(archive), check="delivery-check.json",
                   evidence=evidence, feedback=feedback, medical_review=medical_review)


def _run(out, dispatch, materials, context, authority, config, fresh):
    t3 = out / "t3"
    status_path = t3 / "status.json"
    search = config["search"]
    args = ("--t2-handoff", dispatch, "--t2-purpose", "dispatch", "--materials", materials, "--out", t3,
            "--method", search["method"], "--budget", search["budget"], "--population", search["population"])
    if not status_path.exists() and (t3 / "batch-context.json").exists() and (t3 / "ledger.sqlite").exists():
        upstream(T3, "region_augmentation", "status", "--out", t3)
    if not status_path.exists() or not _t3_status(status_path, context)["rounds"]:
        fresh()
        upstream(T3, "region_augmentation", "batch", *args, "--batch-id", context["batch_id"], "--round-id", "initial",
                 "--count", search["first_count"], "--seed", search["seed"],
                 "--top-k", min(search["budget"], search["first_count"]))
    status = _t3_status(status_path, context)
    evidence = []
    number = 1
    expected_id = "initial"
    while True:
        fresh()
        rows = status["rounds"]
        row = rows[number - 1]
        _match(row, {"round_id": expected_id}, "T3 requested round")
        manifest = _manifest(t3, row, context, config["dispatch_sha256"], authority["dispatchScope"])
        archive, report, receipt, published = _publication(out, rows[:number], manifest, status_path, context,
                                                           config["dispatch_sha256"])
        evidence.append({
            "round_id": expected_id, "round_number": number, "t3_manifest": manifest.relative_to(out).as_posix(),
            "t3_manifest_sha256": row["details"]["manifest_sha256"], "t4_report": report.relative_to(out).as_posix(),
            "t4_report_sha256": _sha256(report),
            "t4_receipt": receipt.relative_to(out).as_posix() if receipt is not None else None,
            "t4_receipt_sha256": _sha256(receipt) if receipt is not None else None,
            "t4_archive": archive.relative_to(out).as_posix(), "t4_publication_id": published["manifest"]["publication_id"],
            "generated_candidate_count": row["generated_candidate_count"],
            "new_pair_count": published["summary"]["round_selected_count"],
        })
        outcome = _outcome(published["summary"])
        if outcome is not None:
            require(len(rows) == number, "existing T3 ledger continues past the T4 stopping round")
            if not _hold_receipt(outcome) and not row["feedback_received"]:
                require(receipt is not None, "T4 did not publish a final selection receipt")
                fresh()
                upstream(T3, "region_augmentation", "feedback", "--out", t3, "--round-id", expected_id, "--input", receipt)
                status = _t3_status(status_path, context)
            return _finish(out, context, authority, config["dispatch_sha256"], status, archive, published, evidence, outcome, fresh)

        directive = (published["feedback"] or {}).get("replenishment")
        require(receipt is not None and directive is not None, "T4 did not request a successor for the current shortfall")
        expected_id = directive["round_id"]
        number = directive["round_number"]
        if len(rows) < number:
            # A new seed per T4-requested round explores without replaying prior outputs.
            seed = (search["seed"] + number - 1) % (2**53)
            fresh()
            upstream(T3, "region_augmentation", "replenish", *args, "--input", receipt, "--seeds", seed,
                     "--top-k", min(search["budget"], directive["requested_candidate_count"]))
            status = _t3_status(status_path, context)
            require(len(status["rounds"]) == number, "T3 did not commit the requested successor")
        successor = status["rounds"][number - 1]["details"]["replenishment"]
        receipt_digest = canonical_digest({key: value for key, value in published["feedback"].items()
                                           if key != "replenishment"})
        _match(successor, {"parent_manifest_sha256": row["details"]["manifest_sha256"],
                           "parent_round_id": row["round_id"], "parent_feedback_sha256": receipt_digest},
               "T3 successor receipt binding")


def run_batch(*, dispatch, materials, out, batch_id, method, seed, budget, population, first_count, recheck=None):
    """Continue one real T2 dispatch, with paths in the result relative to its output directory."""
    dispatch, materials, out = (Path(path).resolve() for path in (dispatch, materials, out))
    require_text(batch_id, "batch_id")
    require_count(seed, "seed")
    require(require_count(budget, "budget") > 0 and require_count(population, "population") > 0,
            "search budget and population must be positive")
    if first_count is not None:
        require(require_count(first_count, "first_count") > 0, "first_count must be positive")

    out.mkdir(parents=True, exist_ok=True)
    with (out / ".batch.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        dispatch_sha = _sha256(dispatch)

        def fresh():
            if recheck is not None:
                recheck()
            require(_sha256(dispatch) == dispatch_sha, "T2 dispatch changed during this batch")

        fresh()
        authority = read_t2(dispatch, purpose="dispatch")
        scope = authority.get("dispatchScope")
        require(authority["generationReady"] and not authority["engineeringOnly"] and scope,
                "a current formal dispatch with tested T3 capability scope is required")
        require(method in (None, scope["method"]), "search method differs from the T2 dispatch scope")
        confirmed = authority["snapshot"]["confirmed_values"]
        loaded, digest = load_materials(materials, allow_missing_spacing=True)
        loaded, digest = resolve_localizations(loaded, digest, purpose="dispatch")
        cases = scope["cases"]
        materials_by_id = {item.id: item for item in loaded}
        covered = [case for case in cases if case["referenceId"] in materials_by_id]
        for case in covered:
            require(materials_by_id[case["referenceId"]].data.sha256 == case["sliceSha256"],
                    "source slice SHA-256 differs from the T2 dispatch scope")
        target, limit = confirmed["targetCount"], confirmed["candidateLimit"]
        context = {"binding": authority["binding"], "batch_id": batch_id, "target_count": target,
                   "candidate_limit": limit, "materials_digest": digest, "engineering_only": False}
        config = {"schema_version": "t5-task-batch-input-1", **context, "dispatch_sha256": dispatch_sha,
                  "search": {"method": scope["method"], "seed": seed, "budget": budget, "population": population,
                             "first_count": first_count if first_count is not None else min(target, limit)}}
        fresh()
        _save(out / "batch-input.json", config)
        summary = {**context, "generated_candidate_count": 0, "selected_count": 0, "missing_count": target,
                   "remaining_candidate_limit": limit}
        if not target or not limit:
            outcome = ("candidate_limit_reached", "candidate_limit_reached") if target else ("delivered", "target_reached")
            result = _result(context, summary, outcome)
        elif not covered or any(case.get("localization") is not None for case in covered):
            reason = "missing_confirmed_material" if not covered else "localization_approval_required"
            tendencies = [{"tendency_id": key, "candidate_count": 0, "selected_count": 0, "zero_result_reasons": [reason]}
                          for key in sorted({case["tendencyId"] for case in cases})]
            result = _result(context, {**summary, "shortfall_reasons": [reason], "tendencies": tendencies},
                             ("material_unavailable", reason))
        else:
            try:
                resolve_caption_format(confirmed.get("readingOutput"), engineering_only=False, requested=None)
            except ValueError as error:
                result = _result(context, {**summary, "shortfall_reasons": [str(error)]},
                                 ("rule_gap", "unsupported_reading_output"))
            else:
                result = _run(out, dispatch, materials, context, authority, config, fresh)
        fresh()
        _save(out / "batch-result.json", result)
        return result
