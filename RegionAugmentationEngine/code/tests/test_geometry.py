import math
import unittest

import numpy as np

from region_augmentation.geometry import InvalidWarp, LocalWarp, long_diameter_mm


class DiameterTests(unittest.TestCase):
    def test_anisotropic_distance_uses_both_pixel_center_axes(self):
        mask = np.zeros((12, 24), dtype=np.uint8)
        mask[3:7, 8:17] = 255
        self.assertAlmostEqual(long_diameter_mm(mask, (2, 0.5)), math.hypot(6, 4))
        self.assertAlmostEqual(long_diameter_mm(mask.T, (0.5, 2)), math.hypot(6, 4))

    def test_degenerate_contours_have_defined_distances(self):
        single = np.zeros((7, 13), dtype=bool)
        single[2, 4] = True
        self.assertEqual(long_diameter_mm(single, (0.7, 0.5)), 0)
        diagonal = np.eye(7, 13, dtype=bool)
        self.assertAlmostEqual(long_diameter_mm(diagonal, (0.7, 0.5)), math.hypot(6 * 0.7, 3))

    def test_missing_scale_empty_or_multiple_lesions_raise(self):
        target = np.zeros((4, 6), dtype=bool)
        target[1, 2] = True
        for invalid_scale in (None, (1,), (1, 0), (1, -1), (1, np.inf), ("1", "1")):
            with self.subTest(scale=invalid_scale), self.assertRaisesRegex(ValueError, "spacing_mm"):
                long_diameter_mm(target, invalid_scale)
        with self.assertRaisesRegex(ValueError, "no target"):
            long_diameter_mm(np.zeros_like(target), (1, 1))
        target[3, 5] = True
        with self.assertRaisesRegex(ValueError, "one 8-connected lesion"):
            long_diameter_mm(target, (1, 1))


class LocalWarpTests(unittest.TestCase):
    def setUp(self):
        self.rows, self.cols = np.indices((53, 81))
        self.target = ((self.rows - 24) / 8) ** 2 + ((self.cols - 41) / 13) ** 2 <= 1
        self.labels = np.where(self.target, 255, 0).astype(np.uint8)
        self.image = (57 * self.rows - 39 * self.cols + np.where(self.target, 1700, -1600)).astype(np.int16)
        self.spacing = (1.2, 0.55)

    @staticmethod
    def expand(warp, axis, amount):
        proposal = warp.points.copy()
        proposal[np.argmax(proposal[:, axis]), axis] += amount
        proposal[np.argmin(proposal[:, axis]), axis] -= amount
        return proposal

    def test_identity_is_exact_and_returns_independent_arrays(self):
        warp = LocalWarp(self.image, self.labels, self.spacing)
        identity_image, identity_labels = warp.render(warp.points)
        np.testing.assert_array_equal(identity_image, self.image, strict=True)
        np.testing.assert_array_equal(identity_labels, self.labels, strict=True)
        self.assertEqual(warp.shape, self.image.shape)
        self.assertEqual(warp.allowed_mask.dtype, np.dtype(bool))
        self.assertTrue(np.issubdtype(warp.points.dtype, np.integer))
        self.assertTrue(np.all((warp.lower <= warp.points) & (warp.points <= warp.upper)))
        identity_image[:] = 0
        identity_labels[:] = 0
        np.testing.assert_array_equal(warp.render(warp.points)[0], self.image, strict=True)
        np.testing.assert_array_equal(warp.render(warp.points)[1], self.labels, strict=True)

    def test_moves_columns_on_a_non_square_grid_and_preserves_ct_values(self):
        warp = LocalWarp(self.image, self.labels, self.spacing)
        proposal = self.expand(warp, axis=1, amount=2)
        image, labels = warp.render(proposal)
        np.testing.assert_array_equal(image[tuple(proposal.T)], self.image[tuple(warp.points.T)], strict=True)
        np.testing.assert_array_equal(labels[tuple(proposal.T)], self.labels[tuple(warp.points.T)], strict=True)
        self.assertEqual(np.flatnonzero(labels.any(axis=0))[0], np.flatnonzero(self.labels.any(axis=0))[0] - 2)
        self.assertEqual(np.flatnonzero(labels.any(axis=0))[-1], np.flatnonzero(self.labels.any(axis=0))[-1] + 2)
        self.assertLess(image.min(), -1000)
        self.assertGreater(image.max(), 1000)

    def test_grid_used_for_intensity_and_nearest_neighbor_labels_is_shared(self):
        row_warp = LocalWarp(self.rows.astype(np.float64), self.labels, self.spacing)
        col_warp = LocalWarp(self.cols.astype(np.float64), self.labels, self.spacing)
        proposal = self.expand(row_warp, axis=0, amount=2)
        row_coords, row_labels = row_warp.render(proposal)
        col_coords, col_labels = col_warp.render(proposal)
        np.testing.assert_array_equal(row_labels, col_labels)
        nearest = tuple(np.floor(np.stack((row_coords, col_coords)) + 0.5).astype(int))
        np.testing.assert_array_equal(row_labels, self.labels[nearest])
        self.assertTrue(np.any(row_coords != np.rint(row_coords)))
        self.assertGreater(long_diameter_mm(row_labels, self.spacing), long_diameter_mm(self.labels, self.spacing))

    def test_explicit_area_and_other_lesion_stay_fixed_and_never_supply_samples(self):
        permitted = (self.rows >= 11) & (self.rows <= 37) & (self.cols >= 20) & (self.cols <= 59)
        protected = (self.rows >= 20) & (self.rows <= 27) & (self.cols >= 57) & (self.cols <= 58)
        image = self.image.copy()
        image[protected] = 31_000
        warp = LocalWarp(image, self.labels, self.spacing, allowed_mask=permitted, protected_mask=protected)
        proposal = warp.points.copy()
        proposal[np.argmin(proposal[:, 1]), 1] -= 2
        augmented, labels = warp.render(proposal)
        self.assertFalse(np.array_equal(labels, self.labels))
        self.assertFalse(warp.allowed_mask[protected].any())
        self.assertFalse(warp.allowed_mask[~permitted].any())
        np.testing.assert_array_equal(augmented[~warp.allowed_mask], image[~warp.allowed_mask], strict=True)
        np.testing.assert_array_equal(labels[~warp.allowed_mask], self.labels[~warp.allowed_mask], strict=True)
        self.assertLessEqual(augmented[~protected].max(), image[~protected].max())
        np.testing.assert_array_equal(warp.render(warp.points)[0], image, strict=True)

    def test_edge_lesion_and_degenerate_slice_have_stable_boundaries(self):
        target = (self.rows <= 8) & (self.cols >= 30) & (self.cols <= 48)
        warp = LocalWarp(self.image, target, self.spacing)
        proposal = warp.points.copy()
        proposal[np.argmax(proposal[:, 0]), 0] += 1
        image, labels = warp.render(proposal)
        np.testing.assert_array_equal(image[0], self.image[0])
        np.testing.assert_array_equal(labels[0], target[0])
        self.assertTrue(labels[9].any())
        line = np.array([[False, True, True, False]])
        thin_warp = LocalWarp(np.zeros(line.shape), line, self.spacing)
        np.testing.assert_array_equal(thin_warp.lower, thin_warp.upper)
        np.testing.assert_array_equal(thin_warp.render(thin_warp.points)[1], line)

    def test_control_coordinates_can_exceed_signed_16_bit_range(self):
        image = np.full((32_805, 17), np.iinfo(np.uint64).max - 1, dtype=np.uint64)
        mask = np.zeros(image.shape, dtype=bool)
        mask[32_790, 8] = True
        warp = LocalWarp(image, mask, self.spacing)
        proposal = warp.points + (1, 0)
        augmented, labels = warp.render(proposal)
        np.testing.assert_array_equal(warp.points, [[32_790, 8]])
        np.testing.assert_array_equal(np.argwhere(labels), [[32_791, 8]])
        np.testing.assert_array_equal(augmented, image, strict=True)

    def test_proposals_with_fractional_positions_collisions_or_folds_raise(self):
        tiny = np.zeros_like(self.target)
        tiny[24, 40:43] = True
        warp = LocalWarp(self.image, tiny, self.spacing, n_controls=2)
        with self.assertRaisesRegex(InvalidWarp, "one integer"):
            warp.render([[24, 40], [24]])
        with self.assertRaisesRegex(InvalidWarp, "integer control positions"):
            warp.render(warp.points + 0.5)
        with self.assertRaisesRegex(InvalidWarp, "bounds"):
            warp.render(warp.points + 100)
        with self.assertRaisesRegex(InvalidWarp, "collide"):
            warp.render(np.broadcast_to(warp.points[0], warp.points.shape))
        with self.assertRaisesRegex(InvalidWarp, "folds or collapses"):
            warp.render(warp.points[::-1])

    def test_rejects_inverse_sampling_outside_the_finite_influence_domain(self):
        row, col = np.indices((160, 190))
        target = ((row - 70) / 30) ** 2 + ((col - 100) / 45) ** 2 <= 1
        warp = LocalWarp((row + col).astype(np.float32), target, (0.78, 0.53))
        offsets = [[-3, 0], [3, -3], [3, 2], [-2, 1], [-2, 2], [1, -1], [-3, 3], [0, 3]]
        proposal = warp.points + offsets
        self.assertTrue(np.all((warp.lower <= proposal) & (proposal <= warp.upper)))
        self.assertTrue(warp.allowed_mask[tuple(proposal.T)].all())
        with self.assertRaisesRegex(InvalidWarp, "samples a forbidden or protected pixel"):
            warp.render(proposal)

    def test_rejects_invalid_source_arrays_and_protected_overlap(self):
        with self.assertRaisesRegex(ValueError, "image must"):
            LocalWarp(self.image[:, :, None], self.labels, self.spacing)
        with self.assertRaisesRegex(ValueError, "allowed_mask"):
            LocalWarp(self.image, self.labels, self.spacing, allowed_mask=self.labels[:-1])
        with self.assertRaisesRegex(ValueError, "overlaps"):
            LocalWarp(self.image, self.labels, self.spacing, protected_mask=self.target)
        with self.assertRaisesRegex(ValueError, "positive foreground value"):
            LocalWarp(self.image, self.labels + (self.rows == 0), self.spacing)
        with self.assertRaisesRegex(ValueError, "n_controls"):
            LocalWarp(self.image, self.labels, self.spacing, n_controls=0)
