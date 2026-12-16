"""Model-grid restoration, frozen weights, and the CT-only adapter contract."""

from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from examples.predict_msd_colon_locator import predict_slice
from region_augmentation.colon_locator import ColonLocator, LAYERS, WEIGHT_FORMAT, prepare_image


class ColonLocatorTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.weights = self.root / "weights.npz"
        arrays = {"format": WEIGHT_FORMAT, "threshold": np.float64(0.5)}
        for name, shape in LAYERS.items():
            arrays[f"{name}.weights"] = np.zeros(shape, dtype=np.float32)
            arrays[f"{name}.bias"] = np.zeros(shape[0], dtype=np.float32)
        # Make the finest skip path copy only soft-tissue intensity for this test.
        arrays["encoder_0_in.weights"][0, 0, 1, 1] = 1
        arrays["encoder_0_out.weights"][0, 0, 1, 1] = 1
        arrays["decoder_0_in.weights"][0, 12, 1, 1] = 1
        arrays["decoder_0_out.weights"][0, 0, 1, 1] = 1
        arrays["logit.weights"][0, 0, 0, 0] = 20
        arrays["logit.bias"][0] = -10
        np.savez_compressed(self.weights, **arrays)

    def test_inference_uses_native_grid_and_preserves_components(self):
        image = np.full((29, 41), -1000, dtype=np.int16)
        image[2:5, 3:6] = 180
        image[15:23, 28:35] = 190
        image[27, 40] = 250
        source = self.root / "ct.npz"
        output = self.root / "prediction.npz"
        np.savez_compressed(source, image=image, spacing_mm=np.array((3.0, 3.0)))
        result = predict_slice(source, self.weights, output)
        expected = np.zeros(image.shape, dtype=np.int32)
        expected[2:5, 3:6] = 1
        expected[15:23, 28:35] = 2
        np.testing.assert_array_equal(result, expected)
        with np.load(output, allow_pickle=False) as artifact:
            self.assertEqual(artifact.files, ["lesion_labels"])
            np.testing.assert_array_equal(artifact["lesion_labels"], expected)

    def test_supplied_reference_is_rejected_at_the_prediction_boundary(self):
        source = self.root / "annotated.npz"
        output = self.root / "prediction.npz"
        np.savez_compressed(source, image=np.zeros((5, 7)), spacing_mm=[1.0, 1.0], lesion_labels=np.ones((5, 7)))
        with self.assertRaisesRegex(ValueError, "only the CT image"):
            predict_slice(source, self.weights, output)
        self.assertFalse(output.exists())

    def test_spacing_controls_regridding_and_requires_calibrated_axes(self):
        image = np.zeros((20, 30), dtype=np.int16)
        channels, grid = prepare_image(image, (1.5, 3.0))
        self.assertEqual(grid.resampled_shape, (10, 30))
        self.assertEqual(grid.restore(channels[0]).shape, image.shape)
        for spacing in ((0, 1), (1, float("inf")), (1,)):
            with self.subTest(spacing=spacing), self.assertRaisesRegex(ValueError, "spacing"):
                prepare_image(image, spacing)

    def test_checked_in_model_and_example_are_byte_bound_and_replayable(self):
        import json

        root = Path(__file__).resolve().parents[1] / "evidence" / "functional-stage" / "localization"
        model_path = root / "model" / "model.json"
        model = json.loads(model_path.read_bytes())
        self.assertTrue(set(model["training_source_ids"]).isdisjoint({"colon_051", "colon_032", "colon_143"}))
        weights = model_path.parent / model["artifact"]["path"]
        with weights.open("rb") as stream:
            self.assertEqual(file_digest(stream, "sha256").hexdigest(), model["artifact"]["sha256"])
        locator = ColonLocator.from_file(weights)
        example = root / "sources" / "examples"
        with np.load(example / "ct-only" / "colon_051-axial-0025.npz", allow_pickle=False) as ct:
            self.assertEqual(set(ct.files), {"image", "spacing_mm"})
            result = locator.predict(ct["image"], ct["spacing_mm"])
        with np.load(example / "predictions" / "colon_051-axial-0025.npz", allow_pickle=False) as predicted:
            np.testing.assert_array_equal(result, predicted["lesion_labels"])


if __name__ == "__main__":
    unittest.main()
