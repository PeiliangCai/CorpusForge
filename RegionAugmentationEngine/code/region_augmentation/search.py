"""Bounded integer control-point search for MHOA, MSCEA, and their combination."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from operator import index

import numpy as np
from numpy.typing import ArrayLike


Evaluator = Callable[[np.ndarray], tuple[float, float]]


@dataclass(frozen=True, eq=False)
class Solution:
    positions: np.ndarray
    objective: float
    violation: float


@dataclass(frozen=True)
class SearchResult:
    evaluations: int
    solutions: tuple[Solution, ...]


class _EvaluationBudget:
    def __init__(self, evaluate: Evaluator, budget: int):
        self.evaluate = evaluate
        self.limit = budget
        self.used = 0

    @property
    def remaining(self) -> int:
        return self.limit - self.used

    def __call__(self, positions: np.ndarray) -> Solution:
        self.used += 1
        objective, violation = map(float, self.evaluate(positions.copy()))
        if not np.isfinite(objective) or not np.isfinite(violation):
            return Solution(positions, -np.inf, np.inf)
        if violation < 0:
            raise ValueError("the evaluator must return a nonnegative constraint violation")
        return Solution(positions, objective, violation)


class _MicroscaleBounds:
    def __init__(
        self, origin: np.ndarray, lower: np.ndarray, upper: np.ndarray, radius: np.ndarray
    ):
        self.hard_lower = lower
        self.hard_upper = upper
        self.radius = radius
        self.lower = origin.copy()
        self.upper = origin.copy()
        self.has_feasible = False
        self._expand(origin)

    def _expand(self, positions: np.ndarray) -> None:
        # Clamp distances first so integer arithmetic stays within the hard bounds.
        low = positions - np.minimum(self.radius, positions - self.hard_lower)
        high = positions + np.minimum(self.radius, self.hard_upper - positions)
        self.lower = np.minimum(self.lower, low)
        self.upper = np.maximum(self.upper, high)

    def record(self, solution: Solution) -> None:
        if solution.violation == 0:
            self.has_feasible = True
            self._expand(solution.positions)

    def exploration_bounds(self) -> tuple[np.ndarray, np.ndarray]:
        if self.has_feasible:
            return self.lower, self.upper
        return self.hard_lower, self.hard_upper


def _integer_coordinates(value: ArrayLike, label: str) -> np.ndarray:
    array = np.asarray(value)
    if array.ndim != 2 or array.shape[1] != 2 or not len(array):
        raise ValueError(f"{label} must have shape (N, 2) with at least one point")
    if array.dtype.kind not in "iu":
        raise ValueError(f"{label} must contain integer coordinates")
    if array.dtype.kind == "u" and np.any(array > np.iinfo(np.int64).max):
        raise ValueError(f"{label} contains a coordinate outside int64")
    return array.astype(np.int64)


def _top_feasible(candidates: Iterable[Solution], top_k: int) -> tuple[Solution, ...]:
    ranked = sorted(
        (candidate for candidate in candidates if candidate.violation == 0),
        key=lambda candidate: -candidate.objective,
    )
    unique: dict[bytes, Solution] = {}
    for candidate in ranked:
        if len(unique) >= top_k:
            break
        unique.setdefault(candidate.positions.tobytes(), candidate)
    return tuple(unique.values())


def _mhoa_trial(neighbors: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    # Draw distinct base and donors for each contour point independently.
    bank_size, point_count, _ = neighbors.shape
    indices = np.array([rng.choice(bank_size, 3, replace=False) for _ in range(point_count)])
    base, first, second = neighbors[indices.T, np.arange(point_count)]
    return base + np.trunc(0.5 * (first - second)).astype(np.int64)


def _de_trial(
    population: list[Solution],
    slot: int,
    lower: np.ndarray,
    upper: np.ndarray,
    rng: np.random.Generator,
) -> np.ndarray:
    parent = population[slot].positions
    if len(population) >= 4:
        indices = rng.choice(len(population) - 1, 3, replace=False)
        indices += indices >= slot
        base, first, second = (population[i].positions for i in indices)
    else:
        # Small populations still get distinct trial draws without fitness evaluations.
        base, first, second = rng.integers(lower, upper, size=(3, *lower.shape), endpoint=True)
    donor = np.clip(base + 0.5 * (first - second), lower, upper)
    mix = rng.random(parent.shape) < 0.9
    movable = np.flatnonzero(lower != upper)
    if movable.size:
        mix.flat[rng.choice(movable)] = True
    positions = np.clip(np.where(mix, np.rint(donor), parent), lower, upper).astype(np.int64)
    if movable.size and np.array_equal(positions, parent):
        coordinate = rng.choice(movable)
        # Pick a different attainable integer when rounding collapses the DE step.
        alternate = rng.integers(lower.flat[coordinate], upper.flat[coordinate])
        positions.flat[coordinate] = alternate + (alternate >= parent.flat[coordinate])
    return positions


def _feasibility_key(solution: Solution) -> tuple[float, float]:
    return solution.violation, -solution.objective


def _trend(before: np.ndarray, after: np.ndarray) -> int:
    """DAS-DE Alg. 1 uses a minimization convention for the observed metric."""
    improves_or_equal = after <= before
    if improves_or_equal.all():
        return 1
    if not improves_or_equal.any():
        return -1
    return 0


def _compare_correlations(
    initial: list[Solution], objective_group: list[Solution], constraint_group: list[Solution]
) -> int:
    """DAS-DE Algs. 1–3 with F negated to compare maximization objectives."""
    if len(initial) < 2:
        return 0
    start_f, start_g = np.array([(-item.objective, item.violation) for item in initial]).T
    f1, g1 = np.array([(-item.objective, item.violation) for item in objective_group]).T
    f2, g2 = np.array([(-item.objective, item.violation) for item in constraint_group]).T
    c1 = _trend(start_g, g1)
    c2 = _trend(start_f, f2)
    if c1 * c2 == -1:
        return c1
    if c1 == 0 and c2 == 1:
        improves = g1 < start_g
        f1, g1 = f1[improves], g1[improves]
    elif c1 == 1 and c2 == 0:
        improves = f2 < start_f
        f2, g2 = f2[improves], g2[improves]
    if not f1.size or not f2.size:
        return 0
    objective_difference = f2.mean() - f1.mean()
    violation_difference = g1.mean() - g2.mean()
    if violation_difference <= 0 < objective_difference:
        return 1
    if objective_difference <= 0 < violation_difference:
        return -1
    if abs(objective_difference) > abs(violation_difference):
        return 1
    if abs(objective_difference) < abs(violation_difference):
        return -1
    return 0


def _correlation_choice(
    population: list[Solution], probes: list[tuple[int, Solution]], rng: np.random.Generator
) -> str:
    initial, objective_group, constraint_group = [], [], []
    for slot, trial in probes:
        parent = population[slot]
        if not np.isfinite(parent.violation) or not np.isfinite(trial.violation):
            continue
        initial.append(parent)
        objective_group.append(trial if trial.objective > parent.objective else parent)
        constraint_group.append(min(parent, trial, key=_feasibility_key))
    kappa = _compare_correlations(initial, objective_group, constraint_group)
    if kappa == 1 or (kappa == 0 and rng.random() < 0.5):
        if any(item.violation == 0 for item in objective_group):
            return "objective"
        return "epsilon"
    if any(item.violation == 0 for item in constraint_group):
        return "feasibility"
    return "frofi"


def _better(trial: Solution, parent: Solution, criterion: str, epsilon: float) -> bool:
    if criterion == "objective" or (
        criterion == "epsilon" and max(trial.violation, parent.violation) <= epsilon
    ):
        return trial.objective > parent.objective
    return _feasibility_key(trial) < _feasibility_key(parent)


def _archive_replacement(population: list[Solution], rejected: list[Solution]) -> None:
    """Reuse objective-improving children rejected by the feasibility rule (FROFI)."""
    if not rejected:
        return
    alternatives = sorted(rejected, key=_feasibility_key)
    by_objective = sorted(range(len(population)), key=lambda i: population[i].objective)
    for group in np.array_split(by_objective, min(2, len(population))):
        if not alternatives:
            break
        worst = max(group, key=lambda i: _feasibility_key(population[i]))
        candidate = alternatives[0]
        if candidate.objective > population[worst].objective:
            population[worst] = alternatives.pop(0)


def _apply_generation(
    population: list[Solution],
    trials: Iterable[tuple[int, Solution]],
    criterion: str,
    epsilon: float,
    bounds: _MicroscaleBounds,
) -> None:
    rejected = []
    feasible_count = sum(item.violation == 0 for item in population)
    for slot, trial in trials:
        parent = population[slot]
        active_criterion = criterion if feasible_count else "feasibility"
        if _better(trial, parent, active_criterion, epsilon):
            population[slot] = trial
            feasible_count += int(trial.violation == 0) - int(parent.violation == 0)
        elif criterion == "frofi" and trial.objective > parent.objective:
            rejected.append(trial)
        bounds.record(trial)
    if criterion == "frofi" and feasible_count:
        _archive_replacement(population, rejected)


def _microscale(
    origin: np.ndarray,
    bounds: _MicroscaleBounds,
    evaluations: _EvaluationBudget,
    population_size: int,
    rng: np.random.Generator,
    neighbors: np.ndarray | None,
) -> list[Solution]:
    population = [evaluations(origin)]
    bounds.record(population[0])
    # A hybrid with at least three evaluations reserves space for both methods.
    population_limit = min(population_size, evaluations.limit)
    if neighbors is not None:
        if evaluations.limit >= 3:
            population_limit = min(max(2, population_limit), evaluations.limit - 1)
        else:
            population_limit = evaluations.limit
    initial_lower, initial_upper = bounds.lower, bounds.upper
    while len(population) < population_limit:
        if neighbors is None:
            positions = rng.integers(initial_lower, initial_upper, endpoint=True)
        else:
            positions = np.clip(_mhoa_trial(neighbors, rng), bounds.hard_lower, bounds.hard_upper)
        candidate = evaluations(positions)
        population.append(candidate)
        bounds.record(candidate)
    if len(population) > population_size:
        population = [min(population, key=_feasibility_key)]

    probe_limit = min(len(population), max(0, evaluations.remaining - 1), evaluations.limit // 20)
    probes = []
    if probe_limit >= 2:
        for slot in rng.choice(len(population), probe_limit, replace=False):
            trial = evaluations(_de_trial(population, slot, *bounds.exploration_bounds(), rng))
            probes.append((slot, trial))
            bounds.record(trial)
    criterion = _correlation_choice(population, probes, rng)
    violations = sorted(item.violation for item in population if np.isfinite(item.violation))
    initial_epsilon = violations[(len(violations) - 1) // 5] if violations else 0.0
    _apply_generation(population, probes, criterion, initial_epsilon, bounds)

    evolution_budget = evaluations.remaining
    while evaluations.remaining:
        snapshot = population.copy()
        count = min(len(snapshot), evaluations.remaining)
        cutoff_remaining = max(0.0, 2.0 * evaluations.remaining / evolution_budget - 1.0)
        epsilon = initial_epsilon * cutoff_remaining**3
        trials = (
            (slot, evaluations(_de_trial(snapshot, slot, *bounds.exploration_bounds(), rng)))
            for slot in range(count)
        )
        _apply_generation(population, trials, criterion, epsilon, bounds)
    return population


def search(
    method: str,
    points: ArrayLike,
    shape: tuple[int, int],
    lower: ArrayLike,
    upper: ArrayLike,
    evaluate: Evaluator,
    *,
    budget: int,
    population_size: int,
    seed: int,
    alpha: float = 0.07,
    top_k: int = 3,
) -> SearchResult:
    """Search absolute integer (row, col) positions on a fixed (height, width) grid.

    The callback returns an objective to maximize and a nonnegative violation.
    Zero violation is feasible. Nonfinite evaluations consume budget and are
    discarded as failed proposals. Callback exceptions propagate to the caller.
    Bounds are inclusive. The first proposal is the source clipped to these bounds.
    """
    if method not in {"mhoa", "mscea", "hybrid"}:
        raise ValueError(f"unknown search method: {method}")
    budget, population_size, top_k = index(budget), index(population_size), index(top_k)
    if budget < 0 or population_size < 1 or top_k < 0:
        raise ValueError("budget and top_k must be nonnegative; population_size must be positive")
    if len(shape) != 2 or any(index(dimension) <= 0 for dimension in shape):
        raise ValueError("shape must contain a positive height and width")
    if not np.isfinite(alpha) or alpha < 0:
        raise ValueError("alpha must be finite and nonnegative")
    shape = np.array(shape, dtype=np.int64)
    points = _integer_coordinates(points, "points")
    lower = _integer_coordinates(lower, "lower")
    upper = _integer_coordinates(upper, "upper")
    if lower.shape != points.shape or upper.shape != points.shape:
        raise ValueError("points, lower, and upper must have the same shape")
    if np.any(points < 0) or np.any(points >= shape):
        raise ValueError("source points must lie inside the image")
    lower = np.maximum(0, lower)
    upper = np.minimum(shape - 1, upper)
    if np.any(lower > upper):
        raise ValueError("hard bounds must include at least one image coordinate per axis")
    if budget == 0:
        return SearchResult(0, ())

    origin = np.clip(points, lower, upper)
    rng = np.random.default_rng(seed)
    evaluations = _EvaluationBudget(evaluate, budget)
    neighbors = None
    if method != "mscea":
        bank_size = max(3, min(population_size, budget))
        neighbors = rng.integers(lower, upper, size=(bank_size, *lower.shape), endpoint=True)
    if method == "mhoa":
        candidates = [evaluations(origin)]
        while evaluations.remaining:
            positions = np.clip(_mhoa_trial(neighbors, rng), lower, upper)
            candidates.append(evaluations(positions))
    else:
        radius = np.floor(min(1.0, alpha) * shape).astype(np.int64)
        bounds = _MicroscaleBounds(origin, lower, upper, radius)
        candidates = _microscale(origin, bounds, evaluations, population_size, rng, neighbors)
    return SearchResult(evaluations.used, _top_feasible(candidates, top_k))
