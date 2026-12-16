"""CPU inference for the frozen MSD colon primary segmentation baseline."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy import ndimage
from scipy.special import logit


WEIGHT_FORMAT = "t3-msd-colon-2d-weights-1"
GRID_SIZE = 144
GRID_MM = 3.0
CT_WINDOWS_HU = ((-150.0, 250.0), (-1000.0, 350.0))
MIN_COMPONENT_AREA_MM2 = 36.0
CONNECTIVITY = np.ones((3, 3), dtype=bool)
BLOCKS = {
    "encoder_0": (2, 8),
    "encoder_1": (8, 12),
    "encoder_2": (12, 16),
    "bottleneck": (16, 24),
    "decoder_2": (40, 16),
    "decoder_1": (28, 12),
    "decoder_0": (20, 8),
}
LAYERS = {
    f"{block}_{suffix}": (outputs, inputs if suffix == "in" else outputs, 3, 3)
    for block, (inputs, outputs) in BLOCKS.items()
    for suffix in ("in", "out")
}
LAYERS["logit"] = (1, 8, 1, 1)


@dataclass(frozen=True)
class ImageGrid:
    native_shape: tuple[int, int]
    resampled_shape: tuple[int, int]
    window: tuple[slice, slice]

    def resample(self, image: np.ndarray, *, order: int) -> np.ndarray:
        ratio = np.array(self.resampled_shape) / self.native_shape
        return ndimage.zoom(image, ratio, order=order, mode="nearest", grid_mode=True)

    def restore(self, model_grid: np.ndarray) -> np.ndarray:
        ratio = np.array(self.native_shape) / self.resampled_shape
        return ndimage.zoom(model_grid[self.window], ratio, order=1, mode="nearest", grid_mode=True)


def prepare_image(image, spacing_mm) -> tuple[np.ndarray, ImageGrid]:
    """Use the full CT plane, restoring it to the native grid after inference."""
    ct = np.asarray(image)
    if ct.ndim != 2 or not ct.size or ct.dtype.kind not in "uif" or not np.isfinite(ct).all():
        raise ValueError("locator requires a nonempty finite 2D CT array in HU")
    spacing = np.asarray(spacing_mm, dtype=np.float64)
    if spacing.shape != (2,) or not np.isfinite(spacing).all() or not np.all(spacing > 0):
        raise ValueError("locator requires positive finite row and column spacing in mm")
    fov = spacing * ct.shape
    isotropic_spacing = max(GRID_MM, float(fov.max() / GRID_SIZE))
    shape = tuple(np.maximum(1, np.rint(fov / isotropic_spacing)).astype(int))
    start = [(GRID_SIZE - length) // 2 for length in shape]
    window = tuple(slice(offset, offset + length) for offset, length in zip(start, shape))
    grid = ImageGrid(ct.shape, shape, window)
    sigma = np.maximum(0.0, (np.array(ct.shape) / shape - 1.0) * 0.5)
    ct = np.clip(ct, -1024.0, 350.0).astype(np.float32)
    resampled = grid.resample(ndimage.gaussian_filter(ct, sigma, mode="nearest"), order=1)
    channels = np.zeros((len(CT_WINDOWS_HU), GRID_SIZE, GRID_SIZE), dtype=np.float32)
    for index, (lower, upper) in enumerate(CT_WINDOWS_HU):
        channels[index][grid.window] = (np.clip(resampled, lower, upper) - lower) / (upper - lower)
    return channels, grid


def forward(image, block, downsample, upsample, concatenate):
    """Share the U-Net topology between the training and inference backends."""
    skips = []
    for level in range(3):
        skip = block(f"encoder_{level}", image)
        skips.append(skip)
        image = downsample(skip)
    image = block("bottleneck", image)
    for level in reversed(range(3)):
        image = block(f"decoder_{level}", concatenate(upsample(image), skips[level]))
    return block("logit", image)


def _convolve(image: np.ndarray, weights: np.ndarray, bias: np.ndarray) -> np.ndarray:
    channels, height, width = image.shape
    size = weights.shape[-1]
    if size == 1:
        return (weights[:, :, 0, 0] @ image.reshape(channels, -1) + bias[:, None]).reshape(-1, height, width)
    pad = size // 2
    padded = np.pad(image, ((0, 0), (pad, pad), (pad, pad)))
    windows = sliding_window_view(padded, (size, size), axis=(1, 2))
    patches = windows.transpose(1, 2, 0, 3, 4).reshape(height * width, -1)
    result = patches @ weights.reshape(len(weights), -1).T + bias
    return result.reshape(height, width, -1).transpose(2, 0, 1)


def _downsample(image: np.ndarray) -> np.ndarray:
    channels, height, width = image.shape
    return image.reshape(channels, height // 2, 2, width // 2, 2).mean(axis=(2, 4))


def _upsample(image: np.ndarray) -> np.ndarray:
    return image.repeat(2, axis=1).repeat(2, axis=2)


def _instances(mask: np.ndarray, spacing_mm) -> np.ndarray:
    components, _ = ndimage.label(mask, structure=CONNECTIVITY)
    counts = np.bincount(components.ravel())
    keep = counts * float(np.prod(spacing_mm)) >= MIN_COMPONENT_AREA_MM2
    keep[0] = False
    mapping = np.zeros(len(keep), dtype=np.int32)
    mapping[keep] = np.arange(1, np.count_nonzero(keep) + 1, dtype=np.int32)
    return mapping[components]


class ColonLocator:
    """Map one radiologically oriented axial CT image and its scale to instance labels."""

    def __init__(self, weights: dict[str, tuple[np.ndarray, np.ndarray]], threshold: float):
        self._weights = weights
        self._logit_threshold = float(logit(threshold))

    @classmethod
    def from_file(cls, path: Path | str) -> ColonLocator:
        expected_keys = {"format", "threshold"}
        expected_keys.update(f"{layer}.{key}" for layer in LAYERS for key in ("weights", "bias"))
        weights = {}
        with np.load(path, allow_pickle=False) as archive:
            if set(archive.files) != expected_keys or archive["format"].shape != () or archive["format"].item() != WEIGHT_FORMAT:
                raise ValueError("invalid colon locator weight format")
            threshold = archive["threshold"]
            if threshold.shape != () or threshold.dtype.kind != "f" or not 0.0 < threshold.item() < 1.0:
                raise ValueError("invalid colon locator probability threshold")
            for layer, shape in LAYERS.items():
                kernel = archive[f"{layer}.weights"]
                bias = archive[f"{layer}.bias"]
                if kernel.shape != shape or bias.shape != (shape[0],):
                    raise ValueError(f"invalid shape for colon locator layer {layer}")
                if any(array.dtype != np.float32 or not np.isfinite(array).all() for array in (kernel, bias)):
                    raise ValueError(f"invalid numerical weights for colon locator layer {layer}")
                weights[layer] = (kernel, bias)
        return cls(weights, threshold.item())

    def _block(self, name: str, image: np.ndarray) -> np.ndarray:
        if name == "logit":
            return _convolve(image, *self._weights[name])
        for suffix in ("in", "out"):
            image = _convolve(image, *self._weights[f"{name}_{suffix}"])
            np.maximum(image, 0.0, out=image)
        return image

    def logits(self, channels: np.ndarray) -> np.ndarray:
        return forward(channels, self._block, _downsample, _upsample, lambda x, y: np.concatenate((x, y)))[0]

    def predict(self, image: np.ndarray, spacing_mm) -> np.ndarray:
        channels, grid = prepare_image(image, spacing_mm)
        native_logits = grid.restore(self.logits(channels))
        return _instances(native_logits >= self._logit_threshold, spacing_mm)
