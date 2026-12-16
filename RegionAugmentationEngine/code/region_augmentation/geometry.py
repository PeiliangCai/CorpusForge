"""Lesion geometry on one axial image, with absolute (row, column) coordinates.

The inverse affine MLS fit follows Schaefer, McPhail and Warren (2006),
Image Deformation Using Moving Least Squares. The T3 references are the
MHOA paper (PDF p. 8, Eqs. 13–18) and Jian-Wei Zhang's
`mls_affine_deformation` in `img_utils.py`, bundled in
`third_party/MHOA/实验整合-2024-0315.zip` → `代码/positive_data_augmentation.zip`.
This implementation uses the annotated contour, a fixed and tapered local
boundary, and one inverse coordinate field for the image and label.
"""

from __future__ import annotations

from operator import index

import numpy as np
from scipy import ndimage


class InvalidWarp(ValueError):
    """A proposal cannot be sampled as a valid local deformation."""


_LESION_CONNECTIVITY = np.ones((3, 3), dtype=bool)


def _spacing(spacing_mm):
    spacing = np.asarray(spacing_mm)
    if spacing.shape != (2,) or spacing.dtype.kind not in "iuf":
        raise ValueError("spacing_mm must give the row and column spacings in millimeters")
    row, col = map(float, spacing)
    if not (np.isfinite((row, col)).all() and row > 0 and col > 0):
        raise ValueError("spacing_mm must contain two finite positive values")
    return row, col


def _binary_mask(mask, name, shape=None):
    array = np.asarray(mask)
    if array.ndim != 2 or array.size == 0 or (shape is not None and array.shape != shape):
        raise ValueError(f"{name} must be a nonempty two-dimensional array on the image grid")
    if array.dtype.kind not in "buif":
        raise ValueError(f"{name} must be binary")
    foreground = array.max()
    if not np.isfinite(foreground) or foreground < 0 or not np.all((array == 0) | (array == foreground)):
        raise ValueError(f"{name} must have background 0 and at most one positive foreground value")
    return array, array.astype(bool, copy=False)


def _positive_lesion_bounds(target):
    rows = np.flatnonzero(target.any(axis=1))
    if not rows.size:
        raise ValueError("mask has no target lesion")
    cols = np.flatnonzero(target.any(axis=0))
    bounds = (slice(rows[0], rows[-1] + 1), slice(cols[0], cols[-1] + 1))
    if ndimage.label(target[bounds], structure=_LESION_CONNECTIVITY)[1] != 1:
        raise ValueError("mask must identify one 8-connected lesion")
    return bounds


def _convex_hull(points):
    """Return the hull of lexicographically ordered, unique integer points."""
    if len(points) < 2:
        return points

    def half_hull(ordered):
        hull = []
        for row, col in ordered:
            while len(hull) >= 2:
                ar, ac = hull[-2]
                br, bc = hull[-1]
                turn = (br - ar) * (col - ac) - (bc - ac) * (row - ar)
                if turn > 0:
                    break
                hull.pop()
            hull.append((row, col))
        return hull

    return half_hull(points)[:-1] + half_hull(reversed(points))[:-1]


def long_diameter_mm(mask, spacing_mm):
    """Return the largest distance between foreground contour pixel centers.

    Pixel (row, col) has its center at (row * row_mm, col * col_mm).
    Two centers of the lesion's outer contour give the endpoints, and a
    one-pixel lesion measures zero. A valid scale and one connected lesion
    are required.
    """
    spacing = _spacing(spacing_mm)
    _, target = _binary_mask(mask, "mask")
    target = target[_positive_lesion_bounds(target)]
    rows = np.flatnonzero(target.any(axis=1))
    first_cols = target.argmax(axis=1)
    last_cols = target.shape[1] - 1 - target[:, ::-1].argmax(axis=1)
    # The leftmost and rightmost centers of each row retain the full convex hull.
    endpoints = []
    for row in rows:
        first, last = int(first_cols[row]), int(last_cols[row])
        endpoints.append((int(row), first))
        if last != first:
            endpoints.append((int(row), last))
    hull = np.asarray(_convex_hull(endpoints), dtype=np.float64)
    diameter = 0.0
    with np.errstate(over="ignore"):
        for i, point in enumerate(hull[:-1]):
            row_mm, col_mm = ((hull[i + 1:] - point) * spacing).T
            diameter = max(diameter, float(np.hypot(row_mm, col_mm).max()))
    if not np.isfinite(diameter):
        raise ValueError("lesion diameter is outside the representable millimeter range")
    return diameter


def _integer_parameter(value, name, minimum):
    try:
        if isinstance(value, (bool, np.bool_)):
            raise TypeError
        result = index(value)
    except TypeError as exc:
        raise ValueError(f"{name} must be an integer >= {minimum}") from exc
    if result < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return result


def _contour_points(target, count):
    contour = target & ~ndimage.binary_erosion(target)
    points = np.argwhere(contour)
    if len(points) <= count:
        return points
    # Farthest-point sampling gives a reproducible spread around the contour.
    distance = np.full(len(points), np.inf)
    selected = np.argmax(np.sum((points - points.mean(axis=0)) ** 2, axis=1))
    controls = []
    for _ in range(count):
        point = points[selected]
        controls.append(point)
        distance = np.minimum(distance, np.sum((points - point) ** 2, axis=1))
        selected = np.argmax(distance)
    return np.asarray(controls)


def _inverse_affine_displacements(queries, destinations, displacements):
    """Fit the inverse displacement to each query by weighted affine least squares."""
    result = np.empty_like(queries)
    block_size = max(1, 262_144 // len(destinations))
    for start in range(0, len(queries), block_size):
        block = slice(start, start + block_size)
        offsets = destinations - queries[block, None, :]
        squared_distances = np.einsum("bni,bni->bn", offsets, offsets)
        weights = 1.0 / np.maximum(squared_distances, 1.0)
        weights /= weights.sum(axis=1, keepdims=True)
        centroids = np.einsum("bn,bni->bi", weights, offsets)
        centered = offsets - centroids[:, None, :]
        weighted = weights[:, :, None] * centered
        covariance = np.einsum("bni,bnj->bij", weighted, centered)
        try:
            affine = np.linalg.solve(covariance, -centroids[:, :, None])[:, :, 0]
        except np.linalg.LinAlgError as exc:
            raise InvalidWarp("affine MLS fit is singular") from exc
        coefficients = weights + np.einsum("bni,bi->bn", weighted, affine)
        fitted = np.einsum("bn,ni->bi", coefficients, displacements)
        matches = squared_distances == 0
        exact = matches.any(axis=1)
        fitted[exact] = displacements[matches[exact].argmax(axis=1)]
        result[block] = fitted
    return result


def _validate_orientation(field):
    """Check the inverse Jacobian at all four corners of each bilinear cell."""
    down = np.diff(field, axis=0)
    across = np.diff(field, axis=1)
    for vertical in (down[:, :-1], down[:, 1:]):
        for horizontal in (across[:-1, :], across[1:, :]):
            determinant = vertical[..., 0] * horizontal[..., 1] - vertical[..., 1] * horizontal[..., 0]
            if np.any(determinant <= 1e-3):
                raise InvalidWarp("deformation folds or collapses the image grid")


def _sample_image(image, coordinates, floor_rc, ceil_rc):
    integer = image.dtype.kind in "iu"
    work_dtype = np.longdouble if integer and image.itemsize == 8 else np.float64
    work_dtype = np.result_type(work_dtype, image.dtype)
    row0, col0 = floor_rc.T
    row1, col1 = ceil_rc.T
    rows, cols = (coordinates - floor_rc).T.astype(work_dtype, copy=False)
    top_left = image[row0, col0]
    top_right = image[row0, col1]
    bottom_left = image[row1, col0]
    bottom_right = image[row1, col1]
    if integer:
        base = top_left.astype(work_dtype)
        top = (top_right - base) * cols
        bottom = (bottom_left - base) * (1 - cols) + (bottom_right - base) * cols
        interpolated = np.rint(base + top * (1 - rows) + bottom * rows)
        limits = np.iinfo(image.dtype)
        # Clamping by assignment also covers platforms with a 64-bit float long double.
        at_minimum = interpolated <= work_dtype.type(limits.min)
        at_maximum = interpolated >= work_dtype.type(limits.max)
        interpolated[at_minimum | at_maximum] = 0
        values = interpolated.astype(image.dtype)
        values[at_minimum] = limits.min
        values[at_maximum] = limits.max
    else:
        top = top_left * (1 - cols) + top_right * cols
        bottom = bottom_left * (1 - cols) + bottom_right * cols
        interpolated = top * (1 - rows) + bottom * rows
        values = interpolated.astype(image.dtype)
        if not np.isfinite(values).all():
            raise InvalidWarp("image interpolation produces a nonfinite value")
    whole_pixel = (floor_rc == ceil_rc).all(axis=1)
    values[whole_pixel] = image[row0[whole_pixel], col0[whole_pixel]]
    return values


class LocalWarp:
    """Render independent lesion proposals from one immutable image and label.

    `points`, `lower` and `upper` are absolute integer (row, col) positions.
    Bounds limit each coordinate by `max_displacement_px`. A proposal also has
    to respect the allowed domain and keep the inverse grid unfolded.
    The domain is the lesion dilated by `margin_px` in each pixel axis,
    intersected with the optional permission mask and excluding protection.
    The image and label retain their original dtype and foreground encoding.
    A supplied spacing is validated and stored; the deformation uses pixel coordinates.
    """

    def __init__(
        self,
        image,
        mask,
        spacing_mm,
        *,
        allowed_mask=None,
        protected_mask=None,
        n_controls=8,
        max_displacement_px=3,
        margin_px=6,
    ):
        original = np.asarray(image)
        if original.ndim != 2 or original.size == 0 or original.dtype.kind not in "iuf":
            raise ValueError("image must be a nonempty two-dimensional numeric array")
        if original.dtype.kind == "f" and not np.isfinite(original).all():
            raise ValueError("image must contain finite values")
        self.shape = original.shape
        self.spacing_mm = _spacing(spacing_mm) if spacing_mm is not None else None
        labels, target = _binary_mask(mask, "mask", self.shape)
        bounds = _positive_lesion_bounds(target)
        n_controls = _integer_parameter(n_controls, "n_controls", 1)
        displacement = min(_integer_parameter(max_displacement_px, "max_displacement_px", 0), max(self.shape))
        margin = min(_integer_parameter(margin_px, "margin_px", 0), max(self.shape))
        self._roi = tuple(
            slice(max(0, axis.start - margin - 1), min(size, axis.stop + margin + 1))
            for axis, size in zip(bounds, self.shape)
        )
        origin = np.array([axis.start for axis in self._roi])
        target_roi = target[self._roi]
        allowed = ndimage.maximum_filter(target_roi, size=2 * margin + 1, mode="constant")
        if allowed_mask is not None:
            _, permitted = _binary_mask(allowed_mask, "allowed_mask", self.shape)
            allowed &= permitted[self._roi]
        if protected_mask is not None:
            _, protected = _binary_mask(protected_mask, "protected_mask", self.shape)
            if np.any(protected[self._roi] & target_roi):
                raise ValueError("protected_mask overlaps the target lesion")
            allowed &= ~protected[self._roi]
        self.allowed_mask = np.zeros(self.shape, dtype=bool)
        self.allowed_mask[self._roi] = allowed

        # Padding fixes the external image edge too, including an edge-touching target.
        distance = ndimage.distance_transform_cdt(np.pad(allowed, 1), metric="chessboard")[1:-1, 1:-1]
        fade = max(1, margin - displacement)
        ramp = np.clip((distance - 1) / fade, 0, 1)
        self._taper = ramp * ramp * (3 - 2 * ramp)
        self._core = self._taper == 1
        source = _contour_points(target_roi, n_controls)
        movable = self._core[tuple(source.T)]
        self.points = source + origin
        self.lower = np.maximum(self.points - displacement, origin)
        self.upper = np.minimum(self.points + displacement, [axis.stop - 1 for axis in self._roi])
        self.lower[~movable] = self.points[~movable]
        self.upper[~movable] = self.points[~movable]
        for array in (self.points, self.lower, self.upper, self.allowed_mask):
            array.setflags(write=False)

        height, width = target_roi.shape
        corners = ((0, 0), (0, width - 1), (height - 1, 0), (height - 1, width - 1))
        fixed = sorted(set(corners).difference(map(tuple, source)))
        self._anchors = np.asarray(fixed, dtype=np.intp).reshape(-1, 2)
        self._source = source
        self._origin = origin
        self._allowed = allowed
        self._grid = np.moveaxis(np.indices(target_roi.shape, dtype=np.float64), 0, -1)
        self._active = np.nonzero(self._taper)
        self._queries = self._grid[self._active]
        self._image = original.copy()
        self._labels = labels.copy()

    def render(self, positions, *, companion_labels=None):
        """Render the image and lesion, optionally sampling an independent label grid too."""
        if companion_labels is not None:
            companion_labels = np.asarray(companion_labels)
            if (companion_labels.shape != self.shape or companion_labels.dtype.kind not in "iu"
                    or np.any(companion_labels < 0)):
                raise ValueError("companion_labels must be non-negative integer labels on the image grid")
        try:
            proposed = np.asarray(positions)
        except (TypeError, ValueError) as exc:
            raise InvalidWarp("proposal must give one integer (row, col) per control") from exc
        if proposed.shape != self.points.shape or proposed.dtype.kind not in "iuf":
            raise InvalidWarp("proposal must give one integer (row, col) per control")
        if not np.all((proposed >= self.lower) & (proposed <= self.upper)):
            raise InvalidWarp("control positions exceed their bounds")
        if proposed.dtype.kind == "f" and not np.array_equal(proposed, np.rint(proposed)):
            raise InvalidWarp("proposal must give integer control positions")
        if np.array_equal(proposed, self.points):
            image, labels = self._image.copy(), self._labels.copy()
            if companion_labels is not None:
                return image, labels, companion_labels.copy()
            return image, labels

        proposed = proposed.astype(np.intp) - self._origin
        moved = np.any(proposed != self._source, axis=1)
        if not np.all(self._core[tuple(proposed[moved].T)]):
            raise InvalidWarp("a moved control enters the fixed boundary or protected region")
        destinations = np.concatenate((proposed, self._anchors))
        if len(np.unique(destinations, axis=0)) != len(destinations):
            raise InvalidWarp("control positions collide")

        offsets = np.concatenate((self._source - proposed, np.zeros_like(self._anchors)))
        displacement = _inverse_affine_displacements(self._queries, destinations, offsets)
        coordinates = self._queries + self._taper[self._active][:, None] * displacement
        rounded = np.rint(coordinates)
        coordinates = np.where(np.abs(coordinates - rounded) <= 1e-9, rounded, coordinates)
        if not np.isfinite(coordinates).all() or not np.all(
            (coordinates >= 0) & (coordinates <= np.array(self._allowed.shape) - 1)
        ):
            raise InvalidWarp("inverse deformation samples outside the local image grid")
        floor_rc = np.floor(coordinates).astype(np.intp)
        ceil_rc = np.ceil(coordinates).astype(np.intp)
        for rows in (floor_rc[:, 0], ceil_rc[:, 0]):
            for cols in (floor_rc[:, 1], ceil_rc[:, 1]):
                if not self._allowed[rows, cols].all():
                    raise InvalidWarp("inverse deformation samples a forbidden or protected pixel")

        field = self._grid.copy()
        field[self._active] = coordinates
        _validate_orientation(field)
        nearest = np.floor(coordinates + 0.5).astype(np.intp)
        labels = self._labels.copy()
        labels_roi = labels[self._roi]
        labels_roi[self._active] = self._labels[self._roi][tuple(nearest.T)]
        if ndimage.label(labels_roi != 0, structure=_LESION_CONNECTIVITY)[1] != 1:
            raise InvalidWarp("sampled target lesion disappears or splits")

        image = self._image.copy()
        image[self._roi][self._active] = _sample_image(self._image[self._roi], coordinates, floor_rc, ceil_rc)
        if companion_labels is not None:
            warped_companion = companion_labels.copy()
            warped_companion[self._roi][self._active] = companion_labels[self._roi][tuple(nearest.T)]
            return image, labels, warped_companion
        return image, labels
