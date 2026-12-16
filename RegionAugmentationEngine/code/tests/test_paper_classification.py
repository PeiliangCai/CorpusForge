import importlib.util
import unittest
from unittest.mock import Mock, patch

import numpy as np

from region_augmentation import paper
from region_augmentation.geometry import InvalidWarp


@unittest.skipUnless(importlib.util.find_spec("cv2"), "install the optional opencv-python-headless")
class MHOAGroupTests(unittest.TestCase):
    def setUp(self):
        gray = np.full((24, 32), 12, dtype=np.uint8)
        gray[5:19, 8:25] = 215
        rgb = np.full((28, 21, 3), 20, dtype=np.uint8)
        rgb[7:23, 4:16] = [234, 215, 191]
        self.sources = (gray, rgb)

    def test_rank_complete_neighborhood_deformations_by_augmented_only_moments(self):
        import cv2

        originals = tuple(image.copy() for image in self.sources)
        result = paper.augment_mhoa_group(self.sources, budget=12, seed=42, radius=2)
        self.assertEqual(result.evaluations, 12)
        self.assertEqual(len(result.solutions), 3)
        self.assertEqual(
            [(solution.loss, solution.trial) for solution in result.solutions],
            sorted((loss, trial) for trial, loss in enumerate(result.trial_losses, 1) if loss is not None)[:3],
        )

        def entropy(image):
            gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
            return paper.two_dimensional_entropy(gray)

        reference = np.array([entropy(image) for image in self.sources])
        for solution in result.solutions:
            candidate = np.array([entropy(image) for image in solution.images])
            self.assertAlmostEqual(
                solution.loss,
                abs(candidate.mean() - reference.mean()) + abs(candidate.var() - 1.1 * reference.var()),
            )
            for source, origins, image, points in zip(
                self.sources, result.source_points, solution.images, solution.positions
            ):
                self.assertGreaterEqual(len(origins), 3)
                self.assertLessEqual(len(origins), 16)
                self.assertEqual(image.dtype, source.dtype)
                self.assertEqual(image.shape, source.shape)
                self.assertTrue(np.any(image != source))
                self.assertTrue(np.all(points >= 0))
                self.assertTrue(np.all(points < source.shape[:2]))
                self.assertTrue(np.all(np.abs(points - origins) <= 2))
        for source, original in zip(self.sources, originals):
            np.testing.assert_array_equal(source, original)

    def test_a_failed_member_consumes_one_evaluation_without_a_partial_group(self):
        second_image_renderer = Mock(side_effect=[InvalidWarp("test warp failure"), self.sources[1].copy()])
        with patch.object(paper, "_full_image_renderer", side_effect=[
            lambda _: self.sources[0].copy(), second_image_renderer,
        ]):
            result = paper.augment_mhoa_group(self.sources, budget=2, seed=42)
        self.assertEqual(result.evaluations, 2)
        self.assertIsNone(result.trial_losses[0])
        self.assertEqual(len(result.solutions), 1)
        self.assertEqual(result.solutions[0].trial, 2)
        self.assertEqual(len(result.solutions[0].images), 2)
