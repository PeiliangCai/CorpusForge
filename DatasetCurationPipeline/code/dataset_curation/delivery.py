"""Turn screened T3 rounds into persistent T4 selections and portable datasets."""

from collections import Counter
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3

from .captions import make_caption, resolve_caption_format
from .delivery_distribution import distribution_report, distribution_rules, replenishment_groups, select_pairs
from .delivery_export import cache_asset, canonical_json, identity, publish, read_delivery, read_pair


__all__ = ["curate_round", "read_delivery", "read_pair"]

_STATUSES = {"passed", "excluded", "pending_review", "rule_gap"}
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS batches (
        scope TEXT PRIMARY KEY,
        context_json TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS rounds (
        scope TEXT NOT NULL REFERENCES batches(scope),
        round_key TEXT NOT NULL,
        round_number INTEGER NOT NULL,
        generation_digest TEXT NOT NULL,
        PRIMARY KEY (scope, round_key),
        UNIQUE (scope, round_number)
    )""",
    """CREATE TABLE IF NOT EXISTS reviews (
        scope TEXT NOT NULL,
        round_key TEXT NOT NULL,
        revision INTEGER NOT NULL,
        request_digest TEXT NOT NULL,
        record_json TEXT NOT NULL,
        PRIMARY KEY (scope, round_key, revision),
        UNIQUE (scope, round_key, request_digest),
        FOREIGN KEY (scope, round_key) REFERENCES rounds(scope, round_key)
    )""",
    """CREATE TABLE IF NOT EXISTS active_reviews (
        scope TEXT NOT NULL,
        round_key TEXT NOT NULL,
        revision INTEGER NOT NULL,
        PRIMARY KEY (scope, round_key),
        FOREIGN KEY (scope, round_key, revision) REFERENCES reviews(scope, round_key, revision)
    )""",
    """CREATE TABLE IF NOT EXISTS acknowledged_receipts (
        scope TEXT NOT NULL,
        round_key TEXT NOT NULL,
        PRIMARY KEY (scope, round_key),
        FOREIGN KEY (scope, round_key) REFERENCES rounds(scope, round_key)
    )""",
)


def _require_text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be non-empty text")
    return value


def _require_count(value, name, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer of at least {minimum}")
    return value


def _required_object(value, name):
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a JSON object")
    return value


def _unique_rows(rows, key, name):
    if not isinstance(rows, list):
        raise ValueError(f"{name} must be a list")
    values = [_require_text(_required_object(item, name).get(key), key) for item in rows]
    if len(set(values)) != len(values):
        raise ValueError(f"{name} repeats a {key}")
    return set(values)


def _validate(screened):
    _required_object(screened, "screening report")
    if screened.get("mode") == "capability_probe" or screened.get("purpose") == "t2_capability_probe":
        raise ValueError("a T2 capability probe cannot be published as a T4 dataset")
    task_id = _require_text(screened.get("task_id"), "task_id")
    binding = _required_object(screened.get("binding"), "binding")
    if not binding or binding.get("task_id", task_id) != task_id:
        raise ValueError("screening report has an invalid task binding")
    _required_object(screened.get("review_binding", binding), "review_binding")
    if (screened.get("batch_id") is None) != (screened.get("round_id") is None):
        raise ValueError("batch_id and round_id must be supplied together")
    if screened.get("batch_id") is not None:
        _require_text(screened["batch_id"], "batch_id")
        _require_text(screened["round_id"], "round_id")
    _require_count(screened.get("target_count"), "target_count")
    _require_count(screened.get("candidate_limit"), "candidate_limit")
    if type(screened.get("engineering_only")) is not bool:
        raise ValueError("engineering_only must be boolean")
    if screened.get("round_number") is not None:
        _require_count(screened["round_number"], "round_number", 1)
    if screened.get("batch_material_available") is not None and type(screened["batch_material_available"]) is not bool:
        raise ValueError("batch_material_available must be boolean or null")
    if screened.get("upstream_feedback_received") is not None and type(screened["upstream_feedback_received"]) is not bool:
        raise ValueError("upstream_feedback_received must be boolean or null")
    tendencies = _unique_rows(screened.get("tendencies"), "tendency_id", "tendencies")
    _unique_rows(screened.get("reviews"), "candidate_id", "reviews")
    if screened.get("candidate_count", len(screened["reviews"])) != len(screened["reviews"]):
        raise ValueError("generated candidate count differs from the screening rows")
    for review in screened["reviews"]:
        if review.get("tendency_id") not in tendencies or review.get("status") not in _STATUSES:
            raise ValueError(f"invalid tendency or screening status for candidate {review['candidate_id']}")
        if review.get("generation_binding", binding) != binding:
            raise ValueError(f"candidate {review['candidate_id']} has a different generation binding")
        if not isinstance(review.get("reasons"), list) or any(not isinstance(reason, str) for reason in review["reasons"]):
            raise ValueError(f"candidate {review['candidate_id']} requires a list of reason codes")
        _required_object(review.get("facts"), "facts")
    return screened


@contextmanager
def _transaction(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=60, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE")
        try:
            for statement in _SCHEMA:
                db.execute(statement)
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise


def _generation_digest(screened):
    if screened.get("manifest_sha256"):
        return screened["manifest_sha256"]
    return identity(sorted((row["candidate_id"], row["tendency_id"], row.get("candidate", {}).get("content_sha256"),
                            row.get("original", {}).get("sha256"), row.get("lesion", {}).get("id"))
                           for row in screened["reviews"]))


def _ignore_hashed_file_locations(value):
    if isinstance(value, list):
        return [_ignore_hashed_file_locations(item) for item in value]
    if isinstance(value, dict):
        return {key: _ignore_hashed_file_locations(item) for key, item in value.items()
                if key != "path" or "sha256" not in value}
    return value


def _request_digest(screened, options):
    operational_metadata = {"manifest_path", "upstream_feedback_received", "round_number"}
    report = {key: value for key, value in screened.items() if key not in operational_metadata}
    return identity([_ignore_hashed_file_locations(report), options])


def _source_assets(screened, cache_dir):
    sources = {}
    for key in ("rule_source", "review_rule_source"):
        if isinstance(screened.get(key), dict):
            sources[key] = cache_asset(cache_dir, screened[key])
    if screened.get("manifest_path") and screened.get("manifest_sha256"):
        sources["t3_manifest"] = cache_asset(
            cache_dir, {"path": screened["manifest_path"], "sha256": screened["manifest_sha256"]})
    for review in screened["reviews"]:
        for item in [review, *review.get("history", [])]:
            descriptor = item.get("review_rule_source")
            if isinstance(descriptor, dict) and not any(row["sha256"] == descriptor["sha256"] for row in sources.values()):
                sources[f"review_rules_{descriptor['sha256']}"] = cache_asset(cache_dir, descriptor)
    return sources


def _choose_pair(screened, review, caption_format):
    original_slice = review.get("assets", {}).get("original_slice")
    candidate_slice = review.get("assets", {}).get("candidate_slice")
    if not original_slice or not candidate_slice:
        return None, "verified_slice_asset_missing"
    if (review.get("unchanged") is True or review["facts"].get("unchanged_image") is True
            or original_slice["sha256"] == candidate_slice["sha256"]):
        return None, "unchanged_candidate"
    lesion_id = review.get("lesion", {}).get("id")
    if not isinstance(lesion_id, str) or not lesion_id:
        return None, "verified_lesion_missing"
    caption = make_caption(review, caption_format)
    if caption is None:
        return None, "no_verified_slice_caption"
    candidate = review.get("candidate", {})
    original = review.get("original", {})
    pair_id = identity({"task_id": screened["task_id"], "batch_id": screened.get("batch_id"),
                        "original_slice": original_slice["sha256"],
                        "candidate_content": candidate.get("content_sha256") or candidate_slice["sha256"],
                        "lesion_id": lesion_id})
    pair = {
        "pair_id": pair_id, "candidate_id": review["candidate_id"], "tendency_id": review["tendency_id"],
        "tendency": review.get("tendency", {}),
        "task_id": screened["task_id"], "batch_id": screened.get("batch_id"), "round_id": screened.get("round_id"),
        "generation_binding": screened["binding"],
        "review_binding": review.get("review_binding", screened.get("review_binding", screened["binding"])),
        "engineering_only": screened["engineering_only"],
        "lesion": review["lesion"], "facts": review["facts"], "caption": caption,
        "caption_path": f"captions/{pair_id}.txt", "material_id": review.get("material_id"),
        "original": original, "candidate": candidate, "allowed_region": review.get("allowed_region"),
    }
    provenance = original.get("provenance") or {}
    group_keys = ("case_id", "patient_id", "case_group", "dataset_split", "split")
    pair["case_grouping"] = {key: provenance[key] for key in group_keys if key in provenance and provenance[key] is not None}
    return pair, None


def _portable_pair(pair, review, cache_dir):
    assets = {name: cache_asset(cache_dir, asset) for name, asset in review["assets"].items()}
    pair["assets"] = assets
    candidate = assets["candidate_slice"]
    pair["image_input"] = {"path": candidate["path"], "purpose": "candidate_pixels"}
    if Path(candidate["path"]).suffix == ".npz":
        pair["image_input"].update({"container": "npz", "array": "image", "scope": pair["caption"]["scope"]})
        pair["annotation"] = {"path": candidate["path"], "container": "npz", "array": "lesion_labels"}
    pair["verification_assets"] = {role: assets[role]["path"] for role in
                                  ("original_overlay", "candidate_overlay", "region_masks") if role in assets}
    for key in ("original", "candidate"):
        pair[key] = {**pair[key], "slice": assets[f"{key}_slice"]}
        if f"{key}_overlay" in assets:
            pair[key]["overlay"] = assets[f"{key}_overlay"]
    if "region_masks" in assets:
        pair["allowed_region"] = assets["region_masks"]
    return pair


def _portable_review(review, assets, rule_assets, pair=None):
    portable = {**review, "assets": assets}
    rules = review.get("review_rule_source")
    if isinstance(rules, dict):
        portable["review_rule_source"] = rule_assets[rules["sha256"]]
    if "history" in review:
        portable["history"] = [_portable_review(item, assets, rule_assets, pair) for item in review["history"]]
    if pair is not None:
        portable.update({key: pair[key] for key in ("original", "candidate", "allowed_region")})
    return portable


def _candidate_decisions(screened, previous_pairs, rules, caption_format, cache_dir, source_assets):
    eligible = []
    known_pair_ids = {pair["pair_id"] for pair in previous_pairs}
    decisions = {}
    for review in screened["reviews"]:
        candidate_id = review["candidate_id"]
        if review["status"] != "passed":
            decisions[candidate_id] = (None, review["status"])
            continue
        pair, reason = _choose_pair(screened, review, caption_format)
        if pair is not None:
            if pair["pair_id"] in known_pair_ids:
                reason = "duplicate_pair"
            else:
                eligible.append(pair)
        decisions[candidate_id] = (pair, reason)
    selected = select_pairs(eligible, previous_pairs, screened["target_count"], rules)
    selected_by_candidate = {pair["candidate_id"]: pair for pair in selected}
    selected_ids = {pair["pair_id"] for pair in selected}
    reviews = []
    pairs = []
    rule_assets = {asset["sha256"]: asset for asset in source_assets.values()}
    for review in screened["reviews"]:
        candidate_id = review["candidate_id"]
        pair, reason = decisions[candidate_id]
        kept = candidate_id in selected_by_candidate
        if kept:
            assert pair is not None
            pair = _portable_pair(pair, review, cache_dir)
            pairs.append(pair)
        elif reason is None:
            reason = "duplicate_pair" if pair["pair_id"] in selected_ids else "target_slot_unavailable"
        assets = (pair["assets"] if kept else {name: {"sha256": asset["sha256"]}
                                                for name, asset in review.get("assets", {}).items()})
        portable = _portable_review(review, assets, rule_assets, pair if kept else None)
        reviews.append({**portable, "selected": kept,
                        "pair_id": pair["pair_id"] if kept else None, "selection_reason": reason})
    return reviews, pairs


def _tendency_totals(records):
    totals = {}
    for record in records:
        for tendency in record["tendencies"]:
            key = tendency["tendency_id"]
            row = totals.setdefault(key, {"tendency_id": key, "candidate_count": 0, "selected_count": 0,
                                           "screening_statuses": Counter(), "reasons": set()})
            row["reasons"].update(tendency.get("reasons", []))
            row["reasons"].update(tendency.get("zero_result_reasons", []))
        for review in record["reviews"]:
            row = totals[review["tendency_id"]]
            row["candidate_count"] += 1
            row["selected_count"] += review["selected"]
            row["screening_statuses"][review["status"]] += 1
            row["reasons"].update(review["reasons"])
            if review["selection_reason"]:
                row["reasons"].add(review["selection_reason"])
    result = []
    for key in sorted(totals):
        row = totals[key]
        reasons = sorted(row.pop("reasons"))
        if not row["candidate_count"] and not reasons:
            reasons = ["no_candidates_generated"]
        result.append({**row, "reasons": reasons, "zero_result_reasons": reasons if not row["selected_count"] else []})
    return result


def _affected_tendencies(records):
    affected = {review["tendency_id"] for record in records for review in record["reviews"] if review["status"] == "rule_gap"}
    affected.update(row["tendency_id"] for record in records for row in record["rule_feedback"] or [])
    return affected


def _available_tendencies(tendencies, affected):
    return {row["tendency_id"]: row["tendency_version"] for row in tendencies
            if row["tendency_id"] not in affected and row.get("tendency_version")
            and "material_unavailable" not in row.get("zero_result_reasons", [])}


def _make_summary(screened, record, previous, context):
    records = [*previous, record]
    pairs = [pair for item in records for pair in item["pairs"]]
    statuses = Counter(review["status"] for item in records for review in item["reviews"])
    generated = statuses.total()
    missing = screened["target_count"] - len(pairs)
    remaining = screened["candidate_limit"] - generated if screened.get("batch_id") is not None else None
    rules = record["distribution_rules"]
    distribution = distribution_report(pairs, screened["target_count"], rules)
    affected = _affected_tendencies(records)
    available = _available_tendencies(record["tendencies"], affected)
    rule_review = bool(affected)
    stop = None
    if record["review_only_reason"]:
        stop = record["review_only_reason"]
    elif missing == 0:
        stop = "target_reached"
    elif remaining == 0:
        stop = "candidate_limit_reached"
    elif record["batch_material_available"] is False:
        stop = "material_unavailable"
    elif rule_review and not available:
        stop = "rule_review_required"
    elif screened.get("batch_id") is None:
        stop = "comparison_complete"
    reasons = []
    if missing:
        reasons = sorted({reason for item in records for review in item["reviews"] if review["selection_reason"]
                          for reason in [review["selection_reason"], *review["reasons"]]})
        if stop:
            reasons.append(stop)
        if not generated:
            reasons.append("no_candidates_generated")
    return {
        **context, "round_id": screened.get("round_id"), "round_number": record["round_number"],
        "review_binding": record["review_binding"], "review_revision": record["revision"],
        "round_candidate_count": len(record["reviews"]), "round_selected_count": len(record["pairs"]),
        "generated_candidate_count": generated, "selected_count": len(pairs), "missing_count": missing,
        "remaining_candidate_limit": remaining, "screening_statuses": dict(statuses),
        "tendencies": _tendency_totals(records), "distribution": distribution,
        "batch_material_available": record["batch_material_available"], "stop_reason": stop,
        "t3_generation_result_reason": record["t3_generation_result_reason"],
        "shortfall_reasons": list(dict.fromkeys(reasons)), "rule_review_required": rule_review,
        "affected_tendency_ids": sorted(affected), "available_replenishment_tendencies": available,
        "review_only_reason": record["review_only_reason"], "upstream_receipt_selection_count": record["upstream_receipt_selection_count"],
        "final": stop is not None and stop != "rule_review_required",
        "rounds": [{"round_id": item["round_id"], "round_number": item["round_number"],
                    "candidate_count": len(item["reviews"]), "selected_count": len(item["pairs"]),
                    "review_binding": item["review_binding"]} for item in records],
    }


def _limit_groups(groups, safe, requested):
    by_tendency = {}
    left = requested
    for group in groups:
        tendency = group["tendency_id"]
        count = min(group["requested_candidate_count"], left)
        if tendency in safe and count:
            by_tendency[tendency] = {**group, "requested_candidate_count": count}
            left -= count
    each, extra = divmod(left, len(safe))
    for index, tendency in enumerate(sorted(safe)):
        count = each + (index < extra)
        if count:
            group = by_tendency.setdefault(tendency, {"tendency_id": tendency, "tendency_version": safe[tendency],
                                                      "requested_candidate_count": 0})
            group["requested_candidate_count"] += count
    return list(by_tendency.values())


def _make_feedback(screened, record, next_round_id, requested_candidate_count):
    summary = record["summary"]
    if screened.get("batch_id") is None or summary["review_only_reason"]:
        return None
    if summary["stop_reason"] == "rule_review_required" and not record["pairs"]:
        return None
    feedback = {
        "schema_version": "t3-t4-feedback-1", "batch_id": screened["batch_id"], "round_id": screened["round_id"],
        "binding": screened["binding"], "simulated_t4": screened["engineering_only"],
        "source": {"producer": "T4", "review_record_ref": "deliverable/reviews.json", "bundle_review_record_ref": "reviews.json"},
        "selected": sorted(({"candidate_id": pair["candidate_id"], "pair_id": pair["pair_id"]}
                           for pair in record["pairs"]), key=lambda row: row["candidate_id"]),
    }
    if screened.get("materials_digest"):
        feedback["materials_digest"] = screened["materials_digest"]
    if screened["engineering_only"]:
        feedback["simulation_note"] = "工程批次实际执行 T4 筛选、配文与计数。"
    if summary["stop_reason"] is None:
        round_number = summary["round_number"] + 1
        successor = next_round_id or f"t4-supplement-{round_number}"
        if successor == screened["round_id"]:
            raise ValueError("next_round_id must differ from the reviewed round")
        missing, remaining = summary["missing_count"], summary["remaining_candidate_limit"]
        groups = replenishment_groups(summary["distribution"], screened["tendencies"], missing, remaining)
        safe = summary["available_replenishment_tendencies"]
        if summary["rule_review_required"]:
            groups = [group for group in groups if group["tendency_id"] in safe]
        requested = requested_candidate_count or max(missing, sum(group["requested_candidate_count"] for group in groups))
        requested = min(requested, remaining)
        if summary["rule_review_required"]:
            groups = _limit_groups(groups, safe, requested)
        directive = {"round_id": successor, "round_number": round_number, "missing_count": missing,
                     "requested_candidate_count": requested, "groups": groups}
        if screened.get("manifest_sha256"):
            directive["parent_manifest_sha256"] = screened["manifest_sha256"]
        feedback["replenishment"] = directive
    return feedback


def _validate_revision(screened, prior):
    binding = screened.get("review_binding", screened["binding"])
    previous = {row["candidate_id"]: row for row in prior["reviews"]}
    evidence_fields = ("status", "reasons", "facts", "review_binding")
    for row in screened["reviews"]:
        candidate_id = row["candidate_id"]
        old = previous[candidate_id]
        if all(old.get(key) == row.get(key) for key in evidence_fields):
            continue
        if binding == prior["review_binding"] and old["status"] != "pending_review":
            raise ValueError(f"same-version evidence cannot overwrite candidate {candidate_id}'s resolved screening")
        if not any(all(old.get(key) == item.get(key) for key in evidence_fields) for item in row.get("history", [])):
            raise ValueError(f"revised candidate {candidate_id} lacks the previous versioned screening record")


def _previous_rounds(db, scope, round_number):
    rows = db.execute("""SELECT rounds.generation_digest, reviews.record_json FROM rounds
                         JOIN reviews USING (scope, round_key)
                         LEFT JOIN active_reviews USING (scope, round_key)
                         WHERE scope = ? AND round_number < ? AND reviews.revision = COALESCE(active_reviews.revision, 1)
                         ORDER BY round_number""",
                      (scope, round_number))
    return [(row["generation_digest"], json.loads(row["record_json"])) for row in rows]


def _check_parent(screened, previous):
    parent_id = screened.get("parent_round_id")
    parent_digest = screened.get("parent_manifest_sha256")
    if parent_id and (not previous or parent_id != previous[-1][1]["round_id"]):
        raise ValueError("this round does not follow its committed parent round")
    if parent_digest and (not previous or parent_digest != previous[-1][0]):
        raise ValueError("this round's parent manifest differs from the committed parent")
    t3_replenishment = screened.get("replenishment") or {}
    feedback_digest = t3_replenishment.get("parent_feedback_sha256")
    if feedback_digest:
        feedback = previous[-1][1]["feedback"] if previous else None
        if not feedback or identity({key: value for key, value in feedback.items() if key != "replenishment"}) != feedback_digest:
            raise ValueError("this T3 supplement does not acknowledge the committed T4 parent receipt")
        directive = feedback.get("replenishment")
        if not directive or directive["round_id"] != screened["round_id"]:
            raise ValueError("this T3 supplement differs from the requested successor round")


def _commit(screened, context, db, scope, cache_dir, options):
    context_json = canonical_json(context)
    db.execute("INSERT INTO batches VALUES (?, ?) ON CONFLICT(scope) DO NOTHING", (scope, context_json))
    if db.execute("SELECT context_json FROM batches WHERE scope = ?", (scope,)).fetchone()[0] != context_json:
        raise ValueError("this batch already uses a different task, rules, materials, target, limit or text format")
    round_key = screened.get("round_id") or "comparison"
    generation_digest = _generation_digest(screened)
    input_digest = _request_digest(screened, options)
    review_binding = screened.get("review_binding", screened["binding"])
    receipt_state = screened.get("upstream_feedback_received")
    review_only_reason = "review_binding_changed" if review_binding != context["binding"] else None
    upstream_receipt_selection_count = None
    round_row = db.execute("SELECT * FROM rounds WHERE scope = ? AND round_key = ?", (scope, round_key)).fetchone()
    if round_row is None:
        round_number = db.execute("SELECT COUNT(*) FROM rounds WHERE scope = ?", (scope,)).fetchone()[0] + 1
    else:
        round_number = round_row["round_number"]
        if generation_digest != round_row["generation_digest"]:
            raise ValueError("this round already has a different T3 candidate manifest")
    if screened.get("round_number") is not None and screened["round_number"] != round_number:
        raise ValueError(f"this round must have round_number {round_number} in the T4 ledger")
    earlier = _previous_rounds(db, scope, round_number)
    previous = [record for _, record in earlier]
    if round_row is not None:
        old_records = db.execute("SELECT request_digest, record_json, revision FROM reviews WHERE scope = ? AND round_key = ? ORDER BY revision",
                                 (scope, round_key)).fetchall()
        active = db.execute("SELECT revision FROM active_reviews WHERE scope = ? AND round_key = ?", (scope, round_key)).fetchone()
        active_revision = active[0] if active else 1
        active_record = json.loads(old_records[active_revision - 1]["record_json"])
        has_successor = db.execute("SELECT 1 FROM rounds WHERE scope = ? AND round_number > ?", (scope, round_number)).fetchone()
        acknowledged = db.execute("SELECT 1 FROM acknowledged_receipts WHERE scope = ? AND round_key = ?", (scope, round_key)).fetchone()
        if receipt_state is True:
            db.execute("INSERT OR IGNORE INTO acknowledged_receipts VALUES (?, ?)", (scope, round_key))
        if review_only_reason is None and (has_successor or acknowledged or receipt_state is True):
            review_only_reason = "upstream_feedback_committed"
        elif review_only_reason is None and receipt_state is not False and screened.get("batch_id") is not None:
            review_only_reason = "upstream_feedback_state_unverified"
        for stored in reversed(old_records):
            stored_record = json.loads(stored["record_json"])
            if stored_record.get("input_digest", stored["request_digest"]) != input_digest:
                continue
            if stored_record["review_only_reason"] == "upstream_feedback_state_unverified" and review_only_reason is None:
                continue
            return stored_record, previous
        _validate_revision(screened, active_record)
        revision = old_records[-1]["revision"] + 1
        if review_only_reason and active_record["feedback"] is not None:
            upstream_receipt_selection_count = len(active_record["feedback"]["selected"])
    else:
        revision = 1
        if review_only_reason is None and receipt_state is True:
            review_only_reason = "upstream_feedback_committed"
        if previous and previous[-1]["summary"]["stop_reason"] is not None:
            raise ValueError(f"cannot add a round after {previous[-1]['summary']['stop_reason']}")
        _check_parent(screened, earlier)
        db.execute("INSERT INTO rounds VALUES (?, ?, ?, ?)", (scope, round_key, round_number, generation_digest))
        if receipt_state is True:
            db.execute("INSERT INTO acknowledged_receipts VALUES (?, ?)", (scope, round_key))
    previous_ids = {row["candidate_id"] for item in previous for row in item["reviews"]}
    current_ids = {row["candidate_id"] for row in screened["reviews"]}
    if previous_ids & current_ids:
        raise ValueError("a candidate ID was already recorded in an earlier round")
    if len(previous_ids) + len(current_ids) > screened["candidate_limit"] and screened.get("batch_id") is not None:
        raise ValueError("this round would exceed the confirmed batch candidate_limit")
    rules = distribution_rules(screened["tendencies"])
    if previous and review_binding == context["binding"] and rules != previous[-1]["distribution_rules"]:
        raise ValueError("the confirmed distribution rules changed within the batch")
    previous_pairs = [pair for item in previous for pair in item["pairs"]]
    sources = _source_assets(screened, cache_dir)
    reviews, pairs = _candidate_decisions(screened, previous_pairs, rules, context["caption_format"], cache_dir, sources)
    request_digest = identity([input_digest, review_only_reason])
    record = {
        "publication_id": identity([scope, round_key, request_digest]), "input_digest": input_digest, "round_id": screened.get("round_id"),
        "round_number": round_number, "revision": revision, "review_binding": review_binding,
        "review_only_reason": review_only_reason, "upstream_receipt_selection_count": upstream_receipt_selection_count,
        "distribution_rules": rules, "source": sources,
        "batch_material_available": screened.get("batch_material_available"), "reviews": reviews, "pairs": pairs,
        "tendencies": screened["tendencies"], "rule_feedback": screened.get("rule_feedback"),
        "rechecks": screened.get("rechecks", []),
        "t3_generation_result_reason": (screened.get("replenishment") or {}).get("result_reason"),
    }
    record["summary"] = _make_summary(screened, record, previous, context)
    record["feedback"] = _make_feedback(screened, record, *options)
    db.execute("INSERT INTO reviews VALUES (?, ?, ?, ?, ?)",
               (scope, round_key, revision, request_digest, canonical_json(record)))
    if review_only_reason is None:
        db.execute("""INSERT INTO active_reviews VALUES (?, ?, ?) ON CONFLICT (scope, round_key)
                      DO UPDATE SET revision = excluded.revision""", (scope, round_key, revision))
    return record, previous


def curate_round(screened, *, state_path, output_dir, caption_format=None, next_round_id=None,
                 requested_candidate_count=None):
    """Commit a screened round and export the resulting cumulative versioned dataset."""
    screened = _validate(screened)
    if next_round_id is not None:
        _require_text(next_round_id, "next_round_id")
    if requested_candidate_count is not None:
        _require_count(requested_candidate_count, "requested_candidate_count", 1)
    caption_format = resolve_caption_format(screened.get("reading_output"), screened["engineering_only"], caption_format)
    context = {
        **{key: screened[key] for key in ("task_id", "binding", "engineering_only", "target_count", "candidate_limit")},
        "batch_id": screened.get("batch_id"), "materials_digest": screened.get("materials_digest"),
        "reading_output": screened.get("reading_output"), "caption_format": caption_format,
    }
    scope = (canonical_json(["batch", screened["batch_id"]]) if screened.get("batch_id") is not None else
             canonical_json(["comparison", screened["task_id"], _generation_digest(screened)]))
    state_path = Path(state_path).resolve()
    cache_dir = state_path.with_name(state_path.name + ".assets")
    with _transaction(state_path) as db:
        record, previous = _commit(screened, context, db, scope, cache_dir, (next_round_id, requested_candidate_count))
    records = [*previous, record]
    snapshot = {
        "publication_id": record["publication_id"], "summary": record["summary"], "feedback": record["feedback"],
        "pairs": [pair for item in records for pair in item["pairs"]],
        "reviews": {"schema_version": "t4-delivery-reviews-1", "task_id": screened["task_id"],
                    "batch_id": screened.get("batch_id"), "engineering_only": screened["engineering_only"],
                    "rounds": [{key: item[key] for key in ("round_id", "round_number", "revision", "review_binding",
                                                         "source", "tendencies", "reviews")} for item in records]},
        "rule_feedback": [item for round_record in records for item in round_record["rule_feedback"] or []],
        "rule_rechecks": [item for round_record in records for item in round_record.get("rechecks", [])],
    }
    paths = publish(Path(output_dir).resolve(), cache_dir, snapshot)
    return {**snapshot, **paths}
