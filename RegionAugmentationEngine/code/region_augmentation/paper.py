"""Classification-paper objectives for use independently of the T3 CT evaluator."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from operator import index

import numpy as np
from numpy.typing import ArrayLike

from .search import Evaluator, Solution, _mhoa_trial, search


def _probability(value: float) -> float:
    value = float(value)
    if not 0 <= value <= 1:
        raise ValueError("source-class probability must be between zero and one")
    return value


class MSCEAEvaluation:
    """TEVC Eqs. (1)–(4), with population variance over the class plus one candidate."""

    def __init__(self, same_class_features: ArrayLike, source_probability: float):
        features = np.asarray(same_class_features, dtype=np.float64)
        if features.ndim != 2 or not all(features.shape) or not np.isfinite(features).all():
            raise ValueError("same_class_features must be a nonempty finite (images, features) matrix")
        self.source_probability = _probability(source_probability)
        self._size = len(features)
        self._mean = features.mean(axis=0)
        residual = features - self._mean
        self._sum_of_squared_residuals = float(np.sum(residual**2))

    def __call__(self, candidate_features: ArrayLike, candidate_probability: float) -> tuple[float, float]:
        features = np.asarray(candidate_features, dtype=np.float64)
        if features.shape != self._mean.shape or not np.isfinite(features).all():
            raise ValueError("candidate_features must be a finite vector matching the class matrix")
        candidate_probability = _probability(candidate_probability)
        # The one-row pooled variance update avoids restacking all same-class features.
        count = self._size + 1
        added_residual = (self._size / count) * float(np.sum((features - self._mean) ** 2))
        objective = (self._sum_of_squared_residuals + added_residual) / count
        violation = max(0.0, self.source_probability - candidate_probability)
        return objective, violation


def make_mscea_evaluator(
    same_class_features: ArrayLike,
    source_probability: float,
    render: Callable[[np.ndarray], np.ndarray],
    classifier: Callable[[np.ndarray], tuple[ArrayLike, float]],
) -> Evaluator:
    """Compose a control-point deformation with a replaceable classifier.

    Provide the classifier's features and probability for the *source* class.
    Use the same classifier and feature extraction for all rows of the class
    matrix and include the source image's row, as in TEVC Eq. (1).
    The renderer maps positions to a grayscale or multichannel uint8 image.
    """
    objective = MSCEAEvaluation(same_class_features, source_probability)

    def evaluate(positions: np.ndarray) -> tuple[float, float]:
        candidate = np.asarray(render(positions))
        if candidate.ndim not in (2, 3) or not all(candidate.shape) or candidate.dtype != np.uint8:
            raise ValueError("render must return a nonempty uint8 image")
        return objective(*classifier(candidate))

    return evaluate


@dataclass(frozen=True, eq=False)
class MSCEAImageSolution(Solution):
    image: np.ndarray


@dataclass(frozen=True)
class MSCEAImageResult:
    evaluations: int
    source_points: np.ndarray
    solutions: tuple[MSCEAImageSolution, ...]


def _uint8_image(source: ArrayLike) -> np.ndarray:
    image = np.asarray(source)
    if image.dtype != np.uint8 or image.ndim not in (2, 3) or not all(image.shape):
        raise ValueError("source must be a nonempty uint8 image")
    if image.ndim == 3 and image.shape[2] not in (1, 3, 4):
        raise ValueError("source channels must be grayscale, RGB, or RGBA")
    return image.copy()


def _grayscale(image: np.ndarray) -> np.ndarray:
    if image.ndim == 2:
        return image
    channels = image.shape[2]
    if channels == 1:
        return image[..., 0]
    import cv2

    code = cv2.COLOR_RGB2GRAY if channels == 3 else cv2.COLOR_RGBA2GRAY
    return cv2.cvtColor(image, code)


def _canny_control_points(image: np.ndarray, thresholds: tuple[float, float]) -> np.ndarray:
    try:
        import cv2
    except ImportError as error:
        raise ImportError("the full-image paper references require opencv-python-headless") from error
    low, high = thresholds
    if not np.isfinite([low, high]).all() or not 0 <= low <= high:
        raise ValueError("Canny thresholds must be finite, nonnegative, and ordered")
    gray = _grayscale(image)
    blurred = cv2.GaussianBlur(gray, (5, 5), 1.0)
    controls = np.argwhere(cv2.Canny(blurred, low, high, L2gradient=True))
    if len(controls) < 3 or np.linalg.matrix_rank(controls - controls[0]) < 2:
        raise ValueError("Canny must find at least three noncollinear edge points")
    return controls


def _full_image_renderer(source: np.ndarray, controls: np.ndarray) -> Callable[[np.ndarray], np.ndarray]:
    from scipy.ndimage import map_coordinates

    from .geometry import InvalidWarp, _inverse_affine_displacements

    shape = source.shape[:2]
    queries = np.indices(shape, dtype=np.float64).reshape(2, -1).T

    def render(positions: np.ndarray) -> np.ndarray:
        if np.array_equal(positions, controls):
            return source.copy()
        destinations, assignments = np.unique(positions, axis=0, return_inverse=True)
        assignments = assignments.ravel()
        if len(destinations) < 3 or np.linalg.matrix_rank(destinations - destinations[0]) < 2:
            raise InvalidWarp("deformed Canny points are collinear")
        offsets = controls - positions
        # A shared destination contributes a single control with its mean offset.
        totals = np.column_stack([
            np.bincount(assignments, weights=offsets[:, axis]) for axis in (0, 1)
        ])
        offsets = totals / np.bincount(assignments)[:, None]
        displacement = _inverse_affine_displacements(queries, destinations, offsets)
        coordinates = queries + displacement
        if not np.isfinite(coordinates).all():
            raise InvalidWarp("affine MLS produced nonfinite coordinates")
        coordinates = np.clip(coordinates, [0, 0], np.array(shape) - 1).T.reshape(2, *shape)
        if source.ndim == 2:
            return map_coordinates(source, coordinates, order=1, mode="nearest", prefilter=False)
        return np.stack(
            [map_coordinates(channel, coordinates, order=1, mode="nearest", prefilter=False)
             for channel in np.moveaxis(source, -1, 0)],
            axis=-1,
        )

    return render


def augment_mscea_image(
    source: ArrayLike,
    same_class_features: ArrayLike,
    classifier: Callable[[np.ndarray], tuple[ArrayLike, float]],
    *,
    budget: int = 300,
    population_size: int = 30,
    seed: int = 0,
    alpha: float = 0.07,
    canny_thresholds: tuple[float, float] = (50, 150),
) -> MSCEAImageResult:
    """Run Canny, full-image affine MLS, and TEVC evaluation on a uint8 source.

    The classifier returns features and source-class probability for each image.
    The reference feature matrix includes the source image's feature row. The
    one-time classifier inference on the source prepares the baseline; the
    identity proposal uses that result and still consumes one evaluation.
    """
    from .geometry import InvalidWarp

    image = _uint8_image(source)
    controls = _canny_control_points(image, canny_thresholds)
    render = _full_image_renderer(image, controls)
    source_features, source_probability = classifier(image.copy())
    score = MSCEAEvaluation(same_class_features, source_probability)
    source_score = score(source_features, source_probability)

    def evaluate(positions):
        if np.array_equal(positions, controls):
            return source_score
        try:
            candidate = render(positions)
        except InvalidWarp:
            return -np.inf, np.inf
        return score(*classifier(candidate))

    shape = image.shape[:2]
    result = search(
        "mscea", controls, shape, np.zeros_like(controls), np.broadcast_to(np.array(shape) - 1, controls.shape),
        evaluate, budget=budget, population_size=population_size, seed=seed, alpha=alpha,
    )
    solutions = tuple(
        MSCEAImageSolution(item.positions, item.objective, item.violation, render(item.positions))
        for item in result.solutions
    )
    return MSCEAImageResult(result.evaluations, controls, solutions)


def two_dimensional_entropy(image: ArrayLike, *, merge_last_bin: bool = False) -> float:
    """Joint entropy in bits of grayscale levels and 4-neighbor integer means.

    The four axial neighbors include zero padding at the image boundaries.
    Enable merge_last_bin for the 65535-bin histogram used by the MHOA archive.
    """
    gray = np.asarray(image)
    if gray.ndim != 2 or not all(gray.shape) or gray.dtype.kind not in "iu":
        raise ValueError("image must be a nonempty 2D integer grayscale array")
    if np.any(gray < 0) or np.any(gray > 255):
        raise ValueError("grayscale levels must be between zero and 255")
    gray = gray.astype(np.int32)
    padded = np.pad(gray, 1)
    neighbor_mean = (
        padded[2:, 1:-1] + padded[:-2, 1:-1] + padded[1:-1, 2:] + padded[1:-1, :-2]
    ) // 4
    encoded = neighbor_mean * 256 + gray
    if merge_last_bin:
        encoded = np.minimum(encoded, 65534)
    counts = np.bincount(encoded.ravel())
    probabilities = counts[counts > 0] / gray.size
    return float(-np.dot(probabilities, np.log2(probabilities)))


def mhoa_loss(
    original_entropy: ArrayLike,
    augmented_entropy: ArrayLike,
    *,
    variance_increment: float = 0.1,
    include_original: bool = False,
) -> float:
    """TPAMI Eq. (6) loss to minimize, or the archive's pooled-moment convention."""
    original = np.asarray(original_entropy, dtype=np.float64)
    augmented = np.asarray(augmented_entropy, dtype=np.float64)
    for values in (original, augmented):
        if values.ndim != 1 or not values.size or not np.isfinite(values).all():
            raise ValueError("each entropy dataset must be a nonempty finite vector")
    if not np.isfinite(variance_increment) or variance_increment < 0:
        raise ValueError("variance_increment must be finite and nonnegative")
    if include_original:
        augmented = np.concatenate((original, augmented))
    return float(
        abs(augmented.mean() - original.mean())
        + abs(augmented.var() - (1.0 + variance_increment) * original.var())
    )


@dataclass(frozen=True, eq=False)
class MHOAGroupSolution:
    trial: int
    loss: float
    positions: tuple[np.ndarray, ...]
    images: tuple[np.ndarray, ...]
    entropies: tuple[float, ...]


@dataclass(frozen=True, eq=False)
class MHOAGroupResult:
    source_points: tuple[np.ndarray, ...]
    source_entropies: tuple[float, ...]
    trial_losses: tuple[float | None, ...]
    solutions: tuple[MHOAGroupSolution, ...]

    @property
    def evaluations(self) -> int:
        return len(self.trial_losses)


def _sample_edge_points(points: np.ndarray, limit: int, rng: np.random.Generator) -> np.ndarray:
    if len(points) <= limit:
        return points
    sampled = points[rng.choice(len(points), limit, replace=False)]
    # Preserve the affine frame even when a seeded sample lies on one line.
    if np.linalg.matrix_rank(sampled - sampled[0]) < 2:
        dr, dc = sampled[1] - sampled[0]
        offsets = points - sampled[0]
        off_line = np.flatnonzero(offsets[:, 0] * dc != offsets[:, 1] * dr)
        sampled[-1] = points[rng.choice(off_line)]
    return sampled


def augment_mhoa_group(
    sources: Iterable[ArrayLike],
    *,
    budget: int = 20,
    population_size: int = 100,
    seed: int = 0,
    radius: int = 2,
    max_control_points: int = 16,
    variance_increment: float = 0.1,
    canny_thresholds: tuple[float, float] = (75, 225),
) -> MHOAGroupResult:
    """Rank up to three same-class image groups using TPAMI Eqs. (6)–(9).

    Each trial deforms each image at its own Canny points. Proposals are clipped
    to the local pixel neighborhood and image grid. One trial consumes one
    evaluation, with None recording a failed warp. The source is a reference
    for the moments. The loss uses the augmented group's own population moments.
    """
    from .geometry import InvalidWarp

    budget, population_size = index(budget), index(population_size)
    radius, max_control_points = index(radius), index(max_control_points)
    if budget < 0 or radius < 0 or population_size < 3 or max_control_points < 3:
        raise ValueError("budget and radius must be nonnegative; at least three neighbors and controls are required")
    if not np.isfinite(variance_increment) or variance_increment < 0:
        raise ValueError("variance_increment must be finite and nonnegative")
    images = tuple(_uint8_image(source) for source in sources)
    if not images:
        raise ValueError("sources must contain at least one image")
    rng = np.random.default_rng(seed)
    controls = tuple(
        _sample_edge_points(_canny_control_points(image, canny_thresholds), max_control_points, rng)
        for image in images
    )
    renders = [_full_image_renderer(image, points) for image, points in zip(images, controls)]
    original_entropy = tuple(two_dimensional_entropy(_grayscale(image)) for image in images)
    neighborhoods = []
    for image, points in zip(images, controls):
        max_position = np.array(image.shape[:2]) - 1
        pixel_radius = min(radius, max(image.shape[:2]))
        lower = np.maximum(0, points - pixel_radius)
        upper = np.minimum(max_position, points + pixel_radius)
        neighbors = rng.integers(lower, upper, size=(population_size, *points.shape), endpoint=True)
        neighborhoods.append((neighbors, lower, upper))

    trial_losses = []
    solutions = []
    for trial in range(1, budget + 1):
        positions = tuple(
            np.clip(_mhoa_trial(neighbors, rng), lower, upper)
            for neighbors, lower, upper in neighborhoods
        )
        try:
            augmented = tuple(render(points) for render, points in zip(renders, positions))
        except InvalidWarp:
            trial_losses.append(None)
            continue
        entropies = tuple(two_dimensional_entropy(_grayscale(image)) for image in augmented)
        loss = mhoa_loss(original_entropy, entropies, variance_increment=variance_increment)
        trial_losses.append(loss)
        solutions.append(MHOAGroupSolution(trial, loss, positions, augmented, entropies))
        solutions.sort(key=lambda item: item.loss)
        del solutions[3:]
    return MHOAGroupResult(controls, original_entropy, tuple(trial_losses), tuple(solutions))
