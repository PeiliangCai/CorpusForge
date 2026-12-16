"""Persistent T3 batch counts and version-bound feedback from T4."""

from collections import Counter
from collections.abc import Callable
from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from .io import InputError, require_count, require_text


_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS batches (
        batch_id TEXT PRIMARY KEY,
        context_json TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS rounds (
        batch_id TEXT NOT NULL REFERENCES batches(batch_id),
        round_id TEXT NOT NULL,
        round_number INTEGER NOT NULL,
        request_json TEXT NOT NULL,
        requested_count INTEGER NOT NULL,
        allocated_count INTEGER NOT NULL,
        generated_count INTEGER NOT NULL,
        unchanged_count INTEGER NOT NULL,
        material_available INTEGER NOT NULL,
        result_json TEXT NOT NULL,
        feedback_json TEXT,
        selected_count INTEGER NOT NULL DEFAULT 0,
        duplicate_pair_count INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (batch_id, round_id),
        UNIQUE (batch_id, round_number)
    )""",
    """CREATE TABLE IF NOT EXISTS candidates (
        batch_id TEXT NOT NULL,
        round_id TEXT NOT NULL,
        candidate_id TEXT NOT NULL,
        unchanged INTEGER NOT NULL,
        PRIMARY KEY (batch_id, candidate_id),
        FOREIGN KEY (batch_id, round_id) REFERENCES rounds(batch_id, round_id)
    )""",
    """CREATE TABLE IF NOT EXISTS selected_pairs (
        batch_id TEXT NOT NULL,
        candidate_id TEXT NOT NULL,
        pair_id TEXT NOT NULL,
        PRIMARY KEY (batch_id, pair_id),
        UNIQUE (batch_id, candidate_id),
        FOREIGN KEY (batch_id, candidate_id) REFERENCES candidates(batch_id, candidate_id)
    )""",
)


def _object(value, label):
    if not isinstance(value, dict):
        raise InputError(f"{label} must be a JSON object")
    return value


def _json(value):
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (ValueError, TypeError) as error:
        raise InputError("ledger data must be JSON with finite numbers") from error


def _check_binding(record, batch_id, binding, label, *, required):
    if (required or "batch_id" in record) and record.get("batch_id") != batch_id:
        raise InputError(f"{label} belongs to a different batch")
    if (required or "binding" in record) and _json(record.get("binding")) != _json(binding):
        raise InputError(f"{label} has a different version binding")


class BatchLedger:
    """Store round generation and feedback in a SQLite database.

    Callbacks execute while the write transaction holds the batch state. Artifact
    writes remain the callback's responsibility. Only committed results are counted.
    """

    def __init__(self, path: str | Path, *, context: dict):
        context = _object(context, "batch context")
        self._batch_id = require_text(context.get("batch_id"), "batch_id")
        if not _object(context.get("binding"), "binding"):
            raise InputError("binding must include version fields")
        require_count(context.get("target_count"), "target_count")
        require_count(context.get("candidate_limit"), "candidate_limit")
        require_text(context.get("materials_digest"), "materials_digest")
        if type(context.get("engineering_only")) is not bool:
            raise InputError("engineering_only must be boolean")
        self._context_json = _json(context)
        self._path = Path(path)
        if str(self._path) == ":memory:":
            raise InputError("batch persistence requires a SQLite file")
        self._path = self._path.resolve()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._transaction(write=True) as db:
            for statement in _SCHEMA:
                db.execute(statement)
            existing_ids = {row["batch_id"] for row in db.execute("SELECT batch_id FROM batches")}
            if existing_ids - {self._batch_id}:
                raise InputError("ledger database is bound to a different batch")
            db.execute(
                "INSERT INTO batches(batch_id, context_json) VALUES (?, ?) ON CONFLICT(batch_id) DO NOTHING",
                (self._batch_id, self._context_json),
            )
            row = db.execute("SELECT context_json FROM batches WHERE batch_id = ?", (self._batch_id,)).fetchone()
            if row["context_json"] != self._context_json:
                raise InputError("batch context changed for an existing batch_id")

    @contextmanager
    def _transaction(self, *, write=False):
        with closing(sqlite3.connect(self._path, timeout=30, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def _existing_round(self, db, round_id):
        return db.execute(
            "SELECT * FROM rounds WHERE batch_id = ? AND round_id = ?", (self._batch_id, round_id),
        ).fetchone()

    def _status(self, db):
        context = json.loads(self._context_json)
        selected_ids = {row["candidate_id"] for row in db.execute(
            "SELECT candidate_id FROM selected_pairs WHERE batch_id = ?", (self._batch_id,),
        )}
        selected_by_tendency = Counter()
        rows = db.execute(
            """SELECT round_id, round_number, requested_count, allocated_count, generated_count,
                      unchanged_count, material_available, feedback_json,
                      selected_count, duplicate_pair_count, result_json
               FROM rounds WHERE batch_id = ? ORDER BY round_number""",
            (self._batch_id,),
        )
        rounds = []
        for row in rows:
            generated = row["generated_count"]
            unchanged = row["unchanged_count"]
            feedback = json.loads(row["feedback_json"]) if row["feedback_json"] is not None else None
            result = json.loads(row["result_json"])
            selected_by_tendency.update(candidate["tendency_id"] for candidate in result["candidates"]
                                        if candidate["candidate_id"] in selected_ids)
            rounds.append({
                "round_id": row["round_id"], "round_number": row["round_number"],
                "requested_count": row["requested_count"], "allocated_count": row["allocated_count"],
                "generated_candidate_count": generated, "unchanged_candidate_count": unchanged,
                "changed_candidate_count": generated - unchanged, "selected_count": row["selected_count"],
                "duplicate_pair_count": row["duplicate_pair_count"],
                "feedback_received": feedback is not None,
                "feedback_pending": bool(generated and feedback is None),
                "feedback_simulated": feedback.get("simulated_t4") if feedback is not None else None,
                "feedback_source": feedback.get("source") if feedback is not None else None,
                "material_available": bool(row["material_available"]),
                "details": result["details"],
            })
        generated = sum(row["generated_candidate_count"] for row in rounds)
        unchanged = sum(row["unchanged_candidate_count"] for row in rounds)
        selected = len(selected_ids)
        remaining = context["candidate_limit"] - generated
        missing = max(0, context["target_count"] - selected)
        latest = rounds[-1] if rounds else None
        stop_reason = None
        if latest and latest["feedback_pending"]:
            stop_reason = "awaiting_feedback"
        elif missing == 0:
            stop_reason = "target_reached"
        elif remaining == 0:
            stop_reason = "candidate_limit_reached"
        elif latest and not latest["material_available"]:
            stop_reason = "material_unavailable"
        return {
            **context, "generated_candidate_count": generated, "unchanged_candidate_count": unchanged,
            "changed_candidate_count": generated - unchanged, "selected_count": selected, "missing_count": missing,
            "selected_pair_count_by_tendency": dict(selected_by_tendency),
            "remaining_candidate_limit": remaining, "stop_reason": stop_reason, "rounds": rounds,
        }

    def status(self) -> dict:
        with self._transaction() as db:
            return self._status(db)

    def publish_status(self, publish: Callable[[dict], None]) -> None:
        """Publish one consistent snapshot while other writes wait."""
        with self._transaction(write=True) as db:
            publish(self._status(db))

    def _replay_round(self, db, round_id, request_json, requested_count):
        existing = self._existing_round(db, round_id)
        if existing is None:
            return None
        if existing["request_json"] != request_json or existing["requested_count"] != requested_count:
            raise InputError(f"round {round_id} already has a different request")
        return json.loads(existing["result_json"])

    def _commit_round(self, db, context, *, round_id, round_number, request_json, requested_count, allocated, result):
        result = _object(result, "generation result")
        candidates = result.get("candidates")
        if not isinstance(candidates, list) or len(candidates) > allocated:
            raise InputError("generated candidates must be a list within the round allocation")
        if type(result.get("material_available")) is not bool:
            raise InputError("generation result material_available must be boolean")
        _object(result.get("details"), "generation result details")
        candidate_rows = []
        for candidate in candidates:
            candidate = _object(candidate, "candidate")
            candidate_id = require_text(candidate.get("candidate_id"), "candidate_id")
            require_text(candidate.get("tendency_id"), "tendency_id")
            _check_binding(candidate, self._batch_id, context["binding"], "candidate", required=False)
            if "round_id" in candidate and candidate["round_id"] != round_id:
                raise InputError("candidate belongs to a different round")
            if "engineering_only" in candidate and candidate["engineering_only"] is not context["engineering_only"]:
                raise InputError("candidate has a different engineering_only binding")
            unchanged = candidate.get("unchanged")
            if type(unchanged) is not bool:
                raise InputError("candidate unchanged must be boolean")
            candidate_rows.append((self._batch_id, round_id, candidate_id, unchanged))
        result = {
            **result, "round_id": round_id, "requested_count": requested_count,
            "allocated_count": allocated, "generated_candidate_count": len(candidates),
        }
        result_json = _json(result)
        db.execute(
            """INSERT INTO rounds(
                batch_id, round_id, round_number, request_json, requested_count, allocated_count,
                generated_count, unchanged_count, material_available, result_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                self._batch_id, round_id, round_number, request_json, requested_count, allocated,
                len(candidates), sum(row[-1] for row in candidate_rows), result["material_available"], result_json,
            ),
        )
        try:
            db.executemany(
                "INSERT INTO candidates(batch_id, round_id, candidate_id, unchanged) VALUES (?, ?, ?, ?)",
                candidate_rows,
            )
        except sqlite3.IntegrityError as error:
            raise InputError("candidate IDs must be unique within the batch") from error
        return json.loads(result_json)

    def run_round(
        self,
        round_id: str,
        *,
        request: dict,
        requested_count: int,
        generate: Callable[[int], dict],
    ) -> dict:
        round_id = require_text(round_id, "round_id")
        requested_count = require_count(requested_count, "requested_count")
        request = _object(request, "round request")
        context = json.loads(self._context_json)
        _check_binding(request, self._batch_id, context["binding"], "round request", required=False)
        if "round_id" in request and request["round_id"] != round_id:
            raise InputError("round request has a different round_id")
        request_json = _json(request)
        with self._transaction(write=True) as db:
            existing = self._replay_round(db, round_id, request_json, requested_count)
            if existing is not None:
                return existing
            status = self._status(db)
            if status["stop_reason"] is not None:
                raise InputError(f"cannot generate round {round_id}: {status['stop_reason']}")
            allocated = min(requested_count, status["remaining_candidate_limit"])
            return self._commit_round(
                db, context, round_id=round_id, round_number=len(status["rounds"]) + 1, request_json=request_json,
                requested_count=requested_count, allocated=allocated, result=generate(allocated),
            )

    def _prepare_feedback(self, context, round_id, feedback):
        feedback = _object(feedback, "feedback")
        _check_binding(feedback, self._batch_id, context["binding"], "feedback", required=True)
        if "round_id" in feedback and feedback["round_id"] != round_id:
            raise InputError("feedback belongs to a different round")
        selections = feedback.get("selected")
        if not isinstance(selections, list):
            raise InputError("feedback selected must be a list")
        candidate_ids, pair_ids = set(), set()
        for selected in selections:
            selected = _object(selected, "selected item")
            candidate_id = require_text(selected.get("candidate_id"), "candidate_id")
            pair_id = require_text(selected.get("pair_id"), "pair_id")
            if candidate_id in candidate_ids or pair_id in pair_ids:
                raise InputError("feedback repeats a candidate or pair within the round")
            candidate_ids.add(candidate_id)
            pair_ids.add(pair_id)
        selection_record = {key: value for key, value in feedback.items() if key != "replenishment"}
        selection_record["selected"] = sorted(selections, key=lambda item: item["candidate_id"])
        return _json(selection_record)

    def _record_feedback(self, db, row, feedback_json):
        round_id = row["round_id"]
        if row["feedback_json"] is not None:
            if row["feedback_json"] != feedback_json:
                stored = json.loads(row["feedback_json"])
                stored.pop("replenishment", None)
                if _json(stored) != feedback_json:
                    raise InputError(f"round {round_id} already has different feedback")
            return

        candidates = dict(db.execute(
            "SELECT candidate_id, unchanged FROM candidates WHERE batch_id = ? AND round_id = ?",
            (self._batch_id, round_id),
        ))
        selections = json.loads(feedback_json)["selected"]
        new_pairs = 0
        for selected in selections:
            candidate_id = selected["candidate_id"]
            if candidate_id not in candidates:
                raise InputError(f"feedback refers to unknown candidate {candidate_id} in round {round_id}")
            if candidates[candidate_id]:
                raise InputError(f"unchanged candidate {candidate_id} cannot count as a selected pair")
            cursor = db.execute(
                """INSERT INTO selected_pairs(batch_id, candidate_id, pair_id) VALUES (?, ?, ?)
                   ON CONFLICT(batch_id, pair_id) DO NOTHING""",
                (self._batch_id, candidate_id, selected["pair_id"]),
            )
            new_pairs += cursor.rowcount
        db.execute(
            """UPDATE rounds SET feedback_json = ?, selected_count = ?, duplicate_pair_count = ?
               WHERE batch_id = ? AND round_id = ?""",
            (feedback_json, new_pairs, len(selections) - new_pairs, self._batch_id, round_id),
        )

    def record_feedback(self, round_id: str, feedback: dict) -> dict:
        round_id = require_text(round_id, "round_id")
        context = json.loads(self._context_json)
        feedback_json = self._prepare_feedback(context, round_id, feedback)
        with self._transaction(write=True) as db:
            row = self._existing_round(db, round_id)
            if row is None:
                raise InputError(f"feedback refers to unknown round {round_id}")
            self._record_feedback(db, row, feedback_json)
            return self._status(db)

    def run_replenishment(self, feedback: dict, *, request: dict, generate: Callable[[dict, dict], dict]) -> dict:
        """Record the latest feedback and its requested successor in one transaction."""
        feedback = _object(feedback, "feedback")
        parent_id = require_text(feedback.get("round_id"), "feedback round_id")
        directive = _object(feedback.get("replenishment"), "replenishment")
        round_id = require_text(directive.get("round_id"), "replenishment round_id")
        round_number = require_count(directive.get("round_number"), "replenishment round_number")
        missing = require_count(directive.get("missing_count"), "replenishment missing_count")
        if "requested_candidate_count" in directive:
            requested = directive["requested_candidate_count"]
        else:
            groups = directive.get("groups", [])
            if not isinstance(groups, list):
                raise InputError("replenishment groups must be an ordered list")
            requests = [_object(group, "replenishment group").get("requested_candidate_count", 0) for group in groups]
            requested = max(missing, sum(require_count(count, "group requested_candidate_count") for count in requests))
        requested = require_count(requested, "requested_candidate_count")
        if round_id == parent_id or round_number < 2:
            raise InputError("a replenishment needs its own round ID and a round number of at least 2")
        if missing and not requested:
            raise InputError("a positive pair shortfall requires a positive requested_candidate_count")
        context = json.loads(self._context_json)
        feedback_json = self._prepare_feedback(context, parent_id, feedback)
        feedback_digest = sha256(feedback_json.encode("utf-8")).hexdigest()
        request_json = _json({"kind": "t4_replenishment", "parent_feedback_sha256": feedback_digest,
                              "replenishment": directive, "search": _object(request, "search request")})
        with self._transaction(write=True) as db:
            existing = self._replay_round(db, round_id, request_json, requested)
            if existing is not None:
                return existing
            parent = db.execute(
                "SELECT * FROM rounds WHERE batch_id = ? ORDER BY round_number DESC LIMIT 1", (self._batch_id,),
            ).fetchone()
            if parent is None or parent["round_id"] != parent_id:
                raise InputError("replenishment must follow feedback for the latest committed round")
            if round_number != parent["round_number"] + 1:
                raise InputError("replenishment round_number must immediately follow its parent round")
            parent_digest = json.loads(parent["result_json"])["details"].get("manifest_sha256")
            if "parent_manifest_sha256" in directive and directive["parent_manifest_sha256"] != parent_digest:
                raise InputError("replenishment parent_manifest_sha256 differs from the committed parent manifest")
            self._record_feedback(db, parent, feedback_json)
            status = self._status(db)
            if status["missing_count"] != missing:
                raise InputError(f"replenishment missing_count differs from the ledger shortfall ({status['missing_count']})")
            if status["stop_reason"] is not None:
                return {"stop_reason": status["stop_reason"], "generated_candidate_count": 0, "allocated_count": 0}
            remaining = status["remaining_candidate_limit"]
            allocated = min(requested, remaining)
            plan = {"round_number": round_number, "parent_round_id": parent_id,
                    "parent_round_number": parent["round_number"], "parent_feedback_sha256": feedback_digest,
                    "parent_manifest_sha256": parent_digest,
                    "target_count": status["target_count"], "selected_count": status["selected_count"],
                    "missing_count": missing, "remaining_candidate_limit_before_round": remaining,
                    "requested_candidate_count": requested, "allocated_candidate_count": allocated}
            result = generate(plan, status)
            return self._commit_round(
                db, context, round_id=round_id, round_number=round_number, request_json=request_json,
                requested_count=requested, allocated=allocated, result=result,
            )
