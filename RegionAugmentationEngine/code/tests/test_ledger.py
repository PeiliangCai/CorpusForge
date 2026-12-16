from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from region_augmentation.io import InputError, load_json, write_json
from region_augmentation.ledger import BatchLedger


def generated(prefix, count, *, unchanged=(), material_available=True):
    return {
        "candidates": [
            {"candidate_id": f"{prefix}-{i}", "tendency_id": "demo", "unchanged": i in unchanged}
            for i in range(count)
        ],
        "material_available": material_available,
        "details": {},
    }


class BatchLedgerTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "batch.sqlite"
        self.context = {
            "batch_id": "engineering-test", "binding": {"rules_version": "v1", "config_revision": 2},
            "target_count": 100, "candidate_limit": 130, "materials_digest": "mock-materials-v1",
            "engineering_only": True,
        }
        self.ledger = BatchLedger(self.path, context=self.context)

    def feedback(self, prefix, count, *, label=None, **fields):
        return {
            "batch_id": self.context["batch_id"], "binding": self.context["binding"],
            "selected": [
                {"candidate_id": f"{prefix}-{i}", "pair_id": f"pair-{label or prefix}-{i}"} for i in range(count)
            ],
            **fields,
        }

    def run_round(self, prefix, requested, *, unchanged=(), material_available=True):
        return self.ledger.run_round(
            prefix, request={"prefix": prefix}, requested_count=requested,
            generate=lambda allowed: generated(
                prefix, allowed, unchanged=unchanged, material_available=material_available,
            ),
        )

    def test_a05_counts_and_feedback_after_candidate_limit(self):
        first = self.run_round("first", 100)
        self.assertEqual(first["allocated_count"], 100)
        self.assertEqual(self.ledger.status()["stop_reason"], "awaiting_feedback")
        with self.assertRaisesRegex(InputError, "awaiting_feedback"):
            self.run_round("different", 100)
        first_status = self.ledger.record_feedback("first", self.feedback("first", 80))
        self.assertEqual(first_status["missing_count"], 20)
        self.assertEqual(first_status["remaining_candidate_limit"], 30)
        second = self.run_round("supplement", 45)
        self.assertEqual(second["allocated_count"], 30)
        self.assertEqual(self.ledger.status()["stop_reason"], "awaiting_feedback")
        final = self.ledger.record_feedback("supplement", self.feedback("supplement", 18))
        self.assertEqual(final["generated_candidate_count"], 130)
        self.assertEqual(final["selected_count"], 98)
        self.assertEqual(final["missing_count"], 2)
        self.assertEqual(final["remaining_candidate_limit"], 0)
        self.assertEqual(final["stop_reason"], "candidate_limit_reached")
        with self.assertRaisesRegex(InputError, "candidate_limit_reached"):
            self.run_round("third", 10)
        self.assertEqual(BatchLedger(self.path, context=self.context).status(), final)

    def test_target_reached_and_material_unavailable_have_distinct_reasons(self):
        self.run_round("complete", 100)
        self.assertEqual(
            self.ledger.record_feedback("complete", self.feedback("complete", 100))["stop_reason"],
            "target_reached",
        )
        with self.assertRaisesRegex(InputError, "target_reached"):
            self.run_round("extra", 1)

        self.ledger = BatchLedger(self.path.with_name("separate.sqlite"), context={**self.context, "batch_id": "separate"})
        result = self.ledger.run_round(
            "no-material", request={}, requested_count=50,
            generate=lambda _: generated("none", 0, material_available=False),
        )
        self.assertEqual(result["generated_candidate_count"], 0)
        status = self.ledger.status()
        self.assertEqual(status["stop_reason"], "material_unavailable")
        self.assertEqual(status["remaining_candidate_limit"], 130)
        self.assertFalse(status["rounds"][0]["feedback_pending"])
        with self.assertRaisesRegex(InputError, "material_unavailable"):
            self.run_round("extra", 1)

    def test_unchanged_counts_as_generated_and_cannot_be_selected(self):
        self.run_round("first", 2, unchanged={1})
        status = self.ledger.status()
        self.assertEqual(status["generated_candidate_count"], 2)
        self.assertEqual(status["unchanged_candidate_count"], 1)
        self.assertEqual(status["changed_candidate_count"], 1)
        with self.assertRaisesRegex(InputError, "unchanged candidate"):
            self.ledger.record_feedback("first", self.feedback("first", 2))
        # The valid first selection in the rejected transaction must be rolled back.
        self.assertEqual(self.ledger.status()["selected_count"], 0)
        status = self.ledger.record_feedback("first", self.feedback("first", 1))
        self.assertEqual(status["selected_count"], 1)
        self.assertEqual(status["remaining_candidate_limit"], 128)

    def test_versions_and_round_membership_rejected(self):
        self.run_round("first", 2)
        with self.assertRaisesRegex(InputError, "version binding"):
            self.ledger.record_feedback("first", self.feedback("first", 1, binding={"rules_version": "old"}))
        with self.assertRaisesRegex(InputError, "different batch"):
            self.ledger.record_feedback("first", self.feedback("first", 1, batch_id="wrong"))
        with self.assertRaisesRegex(InputError, "unknown candidate"):
            self.ledger.record_feedback("first", self.feedback("wrong", 1))
        with self.assertRaisesRegex(InputError, "batch context changed"):
            BatchLedger(self.path, context={**self.context, "materials_digest": "different"})
        with self.assertRaisesRegex(InputError, "bound to a different batch"):
            BatchLedger(self.path, context={**self.context, "batch_id": "wrong"})
        self.assertEqual(self.ledger.status()["rounds"][0]["details"], {})
        self.assertEqual(self.ledger.status()["stop_reason"], "awaiting_feedback")

    def test_same_round_replays_and_cross_round_pair_ids_count_once(self):
        first = self.run_round("first", 2)

        def fail(_):
            raise AssertionError("an idempotent replay must not run the callback")

        replay = self.ledger.run_round(
            "first", request={"prefix": "first"}, requested_count=2, generate=fail,
        )
        self.assertEqual(replay, first)
        with self.assertRaisesRegex(InputError, "different request"):
            self.ledger.run_round("first", request={"prefix": "different"}, requested_count=2, generate=fail)
        initial = self.feedback("first", 2)
        invalid = {**initial, "selected": [
            initial["selected"][0], {"candidate_id": "first-0", "pair_id": "duplicate-description"},
        ]}
        with self.assertRaisesRegex(InputError, "repeats a candidate"):
            self.ledger.record_feedback("first", invalid)
        first_status = self.ledger.record_feedback("first", initial)
        self.assertEqual(
            self.ledger.record_feedback("first", {**initial, "selected": initial["selected"][::-1]}), first_status,
        )
        with self.assertRaisesRegex(InputError, "different feedback"):
            self.ledger.record_feedback("first", self.feedback("first", 1))
        self.run_round("supplement", 3)
        with self.assertRaisesRegex(InputError, "unknown candidate"):
            self.ledger.record_feedback("supplement", self.feedback("first", 1))
        status = self.ledger.record_feedback("supplement", self.feedback("supplement", 3, label="first"))
        self.assertEqual(status["selected_count"], 3)
        self.assertEqual(status["rounds"][1]["duplicate_pair_count"], 2)
        self.assertEqual(status["rounds"][1]["selected_count"], 1)

    def test_generator_failures_can_retry_and_overallocation_rolls_back(self):
        def fail(_):
            raise RuntimeError("generator failed")

        with self.assertRaisesRegex(RuntimeError, "generator failed"):
            self.ledger.run_round("first", request={}, requested_count=3, generate=fail)
        with self.assertRaisesRegex(InputError, "within the round allocation"):
            self.ledger.run_round(
                "first", request={}, requested_count=2, generate=lambda allowed: generated("bad", allowed + 1),
            )
        repeated = generated("bad", 1)
        repeated["candidates"].extend(repeated["candidates"].copy())
        with self.assertRaisesRegex(InputError, "unique within the batch"):
            self.ledger.run_round("first", request={}, requested_count=2, generate=lambda _: repeated)
        self.assertEqual(self.ledger.status()["rounds"], [])
        result = self.run_round("first", 2)
        self.assertEqual(result["generated_candidate_count"], 2)

    def test_two_instances_serialize_and_replay_generation(self):
        peer = BatchLedger(self.path, context=self.context)
        generating, waiting, release = (Event() for _ in range(3))
        calls = []

        def generate(allocated):
            calls.append(allocated)
            generating.set()
            self.assertTrue(release.wait(timeout=5))
            return generated("first", allocated)

        def replay():
            waiting.set()
            return peer.run_round("first", request={}, requested_count=100, generate=generate)

        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(self.ledger.run_round, "first", request={}, requested_count=100, generate=generate)
            try:
                self.assertTrue(generating.wait(timeout=5))
                retry = workers.submit(replay)
                self.assertTrue(waiting.wait(timeout=5))
            finally:
                release.set()
            self.assertEqual(first.result(timeout=5), retry.result(timeout=5))
        self.assertEqual(calls, [100])
        with self.assertRaisesRegex(InputError, "awaiting_feedback"):
            peer.run_round("second", request={}, requested_count=100, generate=generate)
        peer.record_feedback("first", self.feedback("first", 80))
        result = self.run_round("supplement", 100)
        self.assertEqual(result["allocated_count"], 30)
        self.assertEqual(peer.status()["generated_candidate_count"], 130)

    def test_status_publish_orders_a_paused_snapshot_before_concurrent_feedback(self):
        self.run_round("initial", 1)
        peer = BatchLedger(self.path, context=self.context)
        snapshot_taken, feedback_started, release = (Event() for _ in range(3))
        published = self.path.with_name("status.json")

        def slow_publish(snapshot):
            self.assertEqual(snapshot["stop_reason"], "awaiting_feedback")
            snapshot_taken.set()
            self.assertTrue(release.wait(timeout=5))
            write_json(published, snapshot)

        def submit_then_publish():
            feedback_started.set()
            peer.record_feedback("initial", self.feedback("initial", 1))
            peer.publish_status(lambda snapshot: write_json(published, snapshot))

        with ThreadPoolExecutor(max_workers=2) as workers:
            old = workers.submit(self.ledger.publish_status, slow_publish)
            try:
                self.assertTrue(snapshot_taken.wait(timeout=5))
                new = workers.submit(submit_then_publish)
                self.assertTrue(feedback_started.wait(timeout=5))
                with self.assertRaises(TimeoutError):
                    new.result(timeout=0.05)
            finally:
                release.set()
            old.result(timeout=5)
            new.result(timeout=5)
        published_status = load_json(published)
        self.assertEqual(published_status, self.ledger.status())
        self.assertEqual(published_status["selected_count"], 1)
        self.assertIsNone(published_status["stop_reason"])

    def test_feedback_drives_a05_with_an_independent_candidate_request(self):
        self.run_round("initial", 100)
        feedback = self.feedback("initial", 80, round_id="initial", replenishment={
            "round_id": "replenished", "round_number": 2, "missing_count": 20,
            "groups": [{"requested_candidate_count": 40}],
        })

        def generate(plan, status):
            self.assertEqual(plan["missing_count"], 20)
            self.assertEqual(plan["requested_candidate_count"], 40)
            self.assertEqual(plan["allocated_candidate_count"], 30)
            self.assertEqual(status["selected_count"], 80)
            return generated("replenished", plan["allocated_candidate_count"])

        first = self.ledger.run_replenishment(feedback, request={}, generate=generate)
        self.assertEqual(first["generated_candidate_count"], 30)
        status = self.ledger.record_feedback("replenished", self.feedback("replenished", 18))
        self.assertEqual(status["selected_count"], 98)
        self.assertEqual(status["missing_count"], 2)
        self.assertEqual(status["stop_reason"], "candidate_limit_reached")
        peer = BatchLedger(self.path, context=self.context)

        def fail(*_):
            raise AssertionError("a replay must not call the generator")

        reordered = {**feedback, "selected": feedback["selected"][::-1]}
        self.assertEqual(peer.run_replenishment(reordered, request={}, generate=fail), first)
        self.assertEqual(peer.status(), status)

    def test_replenishment_counts_actual_unique_pairs_by_tendency_and_rolls_back(self):
        self.run_round("initial", 2)
        self.ledger.record_feedback("initial", self.feedback("initial", 2))

        def another_tendency(count):
            result = generated("reviewed", count)
            for candidate in result["candidates"]:
                candidate["tendency_id"] = "other-tendency"
            return result

        self.ledger.run_round("reviewed", request={}, requested_count=3, generate=another_tendency)
        initial_status = self.ledger.status()
        directive = {"round_id": "third", "round_number": 3, "missing_count": 95, "requested_candidate_count": 1}
        feedback = self.feedback("reviewed", 3, label="initial", round_id="reviewed", replenishment=directive)

        def fail(*_):
            raise RuntimeError("unavailable generation")

        with self.assertRaisesRegex(InputError, "shortfall \\(97\\)"):
            self.ledger.run_replenishment(feedback, request={}, generate=fail)
        self.assertEqual(self.ledger.status(), initial_status)
        directive["missing_count"] = 97
        with self.assertRaisesRegex(RuntimeError, "unavailable generation"):
            self.ledger.run_replenishment(feedback, request={}, generate=fail)
        self.assertEqual(self.ledger.status(), initial_status)

        result = self.ledger.run_replenishment(
            feedback, request={}, generate=lambda plan, _: generated("third", plan["allocated_candidate_count"]),
        )
        self.assertEqual(result["generated_candidate_count"], 1)
        status = self.ledger.status()
        self.assertEqual(status["selected_pair_count_by_tendency"], {"demo": 2, "other-tendency": 1})
        self.assertEqual(status["rounds"][1]["duplicate_pair_count"], 2)
        self.assertEqual(status["selected_count"], 3)

    def test_two_instances_share_one_feedback_and_replenishment_commit(self):
        self.run_round("initial", 2)
        peer = BatchLedger(self.path, context=self.context)
        generating, waiting, release = (Event() for _ in range(3))
        feedback = self.feedback("initial", 1, round_id="initial", replenishment={
            "round_id": "second", "round_number": 2, "missing_count": 99, "requested_candidate_count": 1,
        })
        calls = []

        def generate(plan, status):
            calls.append((plan["allocated_candidate_count"], status["selected_count"]))
            generating.set()
            self.assertTrue(release.wait(timeout=5))
            return generated("second", 1)

        def replay():
            waiting.set()
            return peer.run_replenishment(feedback, request={}, generate=generate)

        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(self.ledger.run_replenishment, feedback, request={}, generate=generate)
            try:
                self.assertTrue(generating.wait(timeout=5))
                retry = workers.submit(replay)
                self.assertTrue(waiting.wait(timeout=5))
            finally:
                release.set()
            self.assertEqual(first.result(timeout=5), retry.result(timeout=5))
        self.assertEqual(calls, [(1, 1)])
        self.assertEqual(peer.status()["selected_count"], 1)
        self.assertEqual(peer.status()["generated_candidate_count"], 3)


if __name__ == "__main__":
    unittest.main()
