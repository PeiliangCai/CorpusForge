import importlib
import unittest
from unittest.mock import patch

import numpy as np

from region_augmentation.paper import (
    MSCEAEvaluation,
    augment_mscea_image,
    make_mscea_evaluator,
    mhoa_loss,
    two_dimensional_entropy,
)
from region_augmentation.search import Solution, search

search_module = importlib.import_module("region_augmentation.search")


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.points = np.array([[2, 5], [8, 20]])
        self.shape = (10, 25)
        self.lower = np.array([[3, -3], [5, 18]])
        self.upper = np.array([[7, 8], [15, 20]])

    def test_inclusive_independent_bounds_and_exact_budget(self):
        for method in ("mhoa", "mscea", "hybrid"):
            for budget in (0, 1, 2, 4, 12, 300):
                with self.subTest(method=method, budget=budget):
                    attempts = []

                    def evaluate(positions):
                        attempts.append(positions.copy())
                        return float(positions.sum()), 0.0

                    result = search(
                        method, self.points, self.shape, self.lower, self.upper, evaluate,
                        budget=budget, population_size=5, seed=7, alpha=0.2,
                    )
                    self.assertEqual(len(attempts), budget)
                    self.assertEqual(result.evaluations, budget)
                    if not budget:
                        self.assertEqual(result.solutions, ())
                        continue
                    np.testing.assert_array_equal(attempts[0], [[3, 5], [8, 20]])
                    attempted = np.stack(attempts)
                    self.assertEqual(attempted.dtype.kind, "i")
                    self.assertTrue((attempted >= np.maximum(self.lower, 0)).all())
                    self.assertTrue((attempted <= np.minimum(self.upper, [9, 24])).all())
                    self.assertLessEqual(len(result.solutions), 3)
                    self.assertEqual(
                        [item.objective for item in result.solutions],
                        sorted([item.objective for item in result.solutions], reverse=True),
                    )
        np.testing.assert_array_equal(self.points, [[2, 5], [8, 20]])

    def test_failed_attempts_count_and_infeasible_never_returned(self):
        for method in ("mhoa", "mscea", "hybrid"):
            outcomes = iter([(np.nan, 0.0), (4.0, np.inf), (-np.inf, 0.0)] + [(6.0, 0.01)] * 9)
            with self.subTest(method=method):
                result = search(
                    method, self.points, self.shape, self.lower, self.upper, lambda _: next(outcomes),
                    budget=12, population_size=4, seed=17,
                )
                self.assertEqual(result.evaluations, 12)
                self.assertEqual(result.solutions, ())
                with self.assertRaises(StopIteration):
                    next(outcomes)

    def test_two_methods_can_recover_when_source_and_nominal_neighborhood_are_infeasible(self):
        # The source and its alpha interval [0, 1] are infeasible.
        for method in ("mscea", "hybrid"):
            for seed in (1, 8, 41):
                attempts = []

                def evaluate(positions):
                    col = int(positions[0, 1])
                    attempts.append(col)
                    return float(col), float(max(0, 8 - col))

                with self.subTest(method=method, seed=seed):
                    result = search(
                        method, [[0, 0]], (3, 30), [[0, 0]], [[0, 12]], evaluate,
                        budget=60, population_size=6, seed=seed, alpha=0.05,
                    )
                    self.assertEqual(len(attempts), 60)
                    self.assertEqual(attempts[0], 0)
                    self.assertTrue(result.solutions)
                    self.assertTrue(all(item.positions[0, 1] >= 8 for item in result.solutions))

    def test_solutions_are_unique_top_three_feasible(self):
        seen = {}

        def evaluate(positions):
            score = float(positions[0, 1])
            violation = float(positions[0, 1] % 2)
            if violation == 0:
                seen.setdefault(score, positions.copy())
            return score, violation

        result = search(
            "mscea", [[0, 5]], (10, 50), [[0, 0]], [[0, 14]], evaluate,
            budget=30, population_size=30, seed=51, alpha=0.4,
        )
        self.assertGreater(len(seen), 3)
        self.assertEqual([item.objective for item in result.solutions], sorted(seen, reverse=True)[:3])
        for item in result.solutions:
            self.assertEqual(item.violation, 0)
            np.testing.assert_array_equal(item.positions, seen[item.objective])

    def test_limited_slot_de_proposals_and_ranking_are_deterministic(self):
        for method in ("mhoa", "mscea", "hybrid"):
            def run(seed):
                attempts = []

                def evaluate(positions):
                    attempts.append(positions.copy())
                    return float(positions[0, 0] * 10 + positions[1, 1]), 0.0

                result = search(
                    method, self.points, self.shape, self.lower, self.upper, evaluate,
                    budget=45, population_size=1, seed=seed, alpha=0.3,
                )
                return np.stack(attempts), [item.positions.tolist() for item in result.solutions]

            with self.subTest(method=method):
                first_attempts, first_solutions = run(10)
                repeat_attempts, repeat_solutions = run(10)
                other_attempts, _ = run(11)
                np.testing.assert_array_equal(first_attempts, repeat_attempts)
                self.assertEqual(first_solutions, repeat_solutions)
                self.assertTrue(np.any(first_attempts != other_attempts))

    def test_hybrid_uses_differential_mhoa_initialization_then_de_within_one_budget(self):
        calls = []

        def mhoa_trial(*args):
            calls.append("mhoa")
            return original_mhoa(*args)

        def de_trial(*args):
            calls.append("de")
            return original_de(*args)

        original_mhoa = search_module._mhoa_trial
        original_de = search_module._de_trial
        with patch.object(search_module, "_mhoa_trial", mhoa_trial):
            with patch.object(search_module, "_de_trial", de_trial):
                result = search(
                    "hybrid", self.points, self.shape, self.lower, self.upper,
                    lambda p: (float(p.sum()), 0.0),
                    budget=5, population_size=5, seed=17,
                )
        self.assertEqual(result.evaluations, 5)
        self.assertEqual(calls, ["mhoa", "mhoa", "mhoa", "de"])

    def test_small_alpha_bounds_expand_only_from_feasible_points(self):
        origin = np.array([[3, 9], [7, 11]])
        lower = np.array([[1, 3], [5, 8]])
        upper = np.array([[5, 15], [9, 25]])
        bounds = search_module._MicroscaleBounds(origin, lower, upper, np.array([1, 3]))
        np.testing.assert_array_equal(bounds.lower, [[2, 6], [6, 8]])
        np.testing.assert_array_equal(bounds.upper, [[4, 12], [8, 14]])
        bounds.record(Solution(np.array([[1, 3], [9, 25]]), 99.0, 0.1))
        np.testing.assert_array_equal(bounds.lower, [[2, 6], [6, 8]])
        np.testing.assert_array_equal(bounds.upper, [[4, 12], [8, 14]])
        bounds.record(Solution(np.array([[2, 6], [8, 14]]), 1.0, 0))
        np.testing.assert_array_equal(bounds.exploration_bounds()[0], [[1, 3], [6, 8]])
        np.testing.assert_array_equal(bounds.exploration_bounds()[1], [[4, 12], [9, 17]])

    def test_initial_microscale_radius_uses_height_and_width_respectively(self):
        attempts = []

        def evaluate(positions):
            attempts.append(positions.copy())
            return 0.0, 0.0

        points = np.array([[6, 17]])
        search(
            "mscea", points, (12, 40), [[0, 0]], [[11, 39]], evaluate,
            budget=16, population_size=16, seed=6, alpha=0.1,
        )
        radius = np.max(np.abs(np.stack(attempts) - points), axis=0)
        np.testing.assert_array_equal(radius, [[1, 4]])

    def test_das_de_correlation_and_selection_rules(self):
        def point(objective, violation):
            return Solution(self.points, objective, violation)

        initial = [point(2, 2), point(2, 3)]
        objectively_better = [point(4, 1), point(3, 2)]
        objectively_worse = [point(1, 0), point(1, 1)]
        compare = search_module._compare_correlations
        self.assertEqual(compare(initial, objectively_better, objectively_worse), 1)
        self.assertEqual(
            compare(initial, [point(4, 3), point(3, 5)], objectively_better), -1,
        )
        self.assertEqual(compare(initial, initial, initial), 0)
        better = search_module._better
        parent, trial = point(5, 0.0), point(10, 0.2)
        self.assertTrue(better(trial, parent, "objective", 0.0))
        self.assertTrue(better(trial, parent, "epsilon", 0.25))
        self.assertFalse(better(trial, parent, "epsilon", 0.1))
        self.assertFalse(better(trial, parent, "feasibility", 0.25))
        self.assertFalse(better(trial, parent, "frofi", 0.25))
        self.assertFalse(better(point(5, 0.0), point(5, 0.2), "objective", 0.0))
        population = [point(4, 0.4), point(7, 0.0), point(5, 0.3), point(6, 0.0)]
        search_module._archive_replacement(population, [point(5.5, 0.5)])
        self.assertIn(5.5, [item.objective for item in population])

    def test_mscea_outputs_terminal_population_and_mhoa_ranks_all_trials(self):
        outcomes = [(1.0, 0.0), (3.0, 0.01)]
        with patch.object(search_module, "_correlation_choice", return_value="objective"):
            result = search(
                "mscea", [[0, 0]], (1, 2), [[0, 0]], [[0, 1]], lambda _: outcomes.pop(0),
                budget=2, population_size=1, seed=3, alpha=0.5,
            )
        self.assertEqual(result.solutions, ())
        outcomes = [(1.0, 0.0), (3.0, 0.01)]
        result = search(
            "mhoa", [[0, 0]], (1, 2), [[0, 0]], [[0, 1]], lambda _: outcomes.pop(0),
            budget=2, population_size=1, seed=3, alpha=0.5,
        )
        self.assertEqual([item.objective for item in result.solutions], [1.0])


class PaperTests(unittest.TestCase):
    def test_mscea_variance_and_violation_by_hand(self):
        score = MSCEAEvaluation([[0, 1], [2, 3]], 0.8)
        objective, violation = score([4, 5], 0.5)
        self.assertAlmostEqual(objective, 16 / 3)
        self.assertAlmostEqual(violation, 0.3)
        self.assertEqual(score([4, 5], 0.8)[1], 0.0)
        self.assertEqual(score([4, 5], 0.9)[1], 0.0)
        with self.assertRaises(ValueError):
            score([4], 0.5)
        with self.assertRaises(ValueError):
            score([4, 5], -0.1)

    def test_mhoa_four_neighbors_and_both_class_variance_conventions(self):
        self.assertEqual(two_dimensional_entropy([[0, 1], [0, 1]]), 1.0)
        boundary_entropy = -2 * (4 / 9) * np.log2(4 / 9) - (1 / 9) * np.log2(1 / 9)
        self.assertAlmostEqual(two_dimensional_entropy(np.full((3, 3), 4)), boundary_entropy)
        self.assertAlmostEqual(mhoa_loss([1, 3], [0, 4]), 2.9)
        self.assertAlmostEqual(mhoa_loss([1, 3], [0, 4], include_original=True), 1.4)

    def test_mhoa_archive_histogram_merges_the_last_two_joint_levels(self):
        gray = np.full((7, 7), 255, dtype=np.uint16)
        gray[3, 3] = 254
        padded = np.pad(gray, 1)
        means = (padded[:-2, 1:-1] + padded[2:, 1:-1] + padded[1:-1, :-2] + padded[1:-1, 2:]) // 4
        counts = np.histogram(256 * means + gray, bins=65535, range=(0, 65535))[0]
        p = counts[counts > 0] / gray.size
        self.assertAlmostEqual(two_dimensional_entropy(gray, merge_last_bin=True), -p @ np.log2(p))
        self.assertGreater(two_dimensional_entropy(gray), two_dimensional_entropy(gray, merge_last_bin=True))

    def test_mscea_accepts_a_classifier_and_evaluates_real_uint8_rendered_arrays(self):
        original = np.zeros((9, 25), dtype=np.uint8)
        original[4, 9] = 255
        samples = []

        def classifier(image):
            self.assertEqual(image.dtype, np.uint8)
            row, col = np.unravel_index(image.argmax(), image.shape)
            samples.append((row, col))
            return [float(row), float(col)], 0.8 if col >= 9 else 0.6

        def render(points):
            dy, dx = points[0] - [4, 9]
            return np.roll(original, (dy, dx), axis=(0, 1))

        evaluate = make_mscea_evaluator([[4, 8], [4, 9], [5, 9]], 0.8, render, classifier)
        result = search(
            "mscea", [[4, 9]], original.shape, [[3, 7]], [[5, 12]], evaluate,
            budget=30, population_size=6, seed=22, alpha=0.3,
        )
        self.assertEqual(len(samples), result.evaluations)
        self.assertTrue(result.solutions)
        self.assertTrue(any(col < 9 for _, col in samples))
        self.assertTrue(all(item.positions[0, 1] >= 9 for item in result.solutions))

    @unittest.skipUnless(importlib.util.find_spec("cv2"), "install the optional opencv-python-headless")
    def test_mscea_full_image_reference_runs_canny_mls_and_returns_three_feasible_images(self):
        gray = np.full((20, 30), 24, dtype=np.uint8)
        gray[6:14, 10:19] = 215
        source = np.repeat(gray[..., None], 3, axis=2)
        scores = []

        def classifier(image):
            rows, cols = np.nonzero(image[..., 0] > 128)
            if rows.size:
                result = [rows.size / 32, rows.mean() / 4, cols.mean() / 4], 0.8 if 65 <= rows.size <= 130 else 0.5
            else:
                result = [0.0, 0.0, 0.0], 0.0
            scores.append(result[1])
            return result

        features = [classifier(np.roll(source, offset, axis=1))[0] for offset in (-1, 0, 1)]
        scores.clear()
        result = augment_mscea_image(source, features, classifier, budget=60, population_size=9, seed=22)
        self.assertEqual(result.evaluations, 60)
        self.assertGreaterEqual(len(result.source_points), 3)
        self.assertLessEqual(len(scores), result.evaluations)
        self.assertIn(0.5, scores)
        self.assertEqual(len(result.solutions), 3)
        self.assertEqual(len({item.image.tobytes() for item in result.solutions}), 3)
        self.assertEqual(
            [item.objective for item in result.solutions],
            sorted([item.objective for item in result.solutions], reverse=True),
        )
        for item in result.solutions:
            self.assertEqual(item.violation, 0.0)
            self.assertEqual(item.image.shape, source.shape)
            self.assertEqual(item.image.dtype, np.uint8)
            self.assertTrue(np.any(item.image != source))
            self.assertEqual(classifier(item.image)[1], 0.8)


if __name__ == "__main__":
    unittest.main()
