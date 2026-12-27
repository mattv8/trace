"""The admissible inputs of a study: independent axes, dependent values and orderings."""

from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import isfinite
from statistics import NormalDist

from ..study_contracts import Ordering, Parameter, Plan

Position = tuple[float, ...]
Vector = dict[str, float]
_BISECTIONS = 48
_LEAST_SHARE = 1e-9  # Of a normal distribution between the bounds. With less, its quantiles have too few digits.


@dataclass(frozen=True)
class Axis:
    """One independent coordinate: 0 is nominal, -1 and +1 are the bounds of its first member.

    A side on which no member can move is left out, so an axis may start or end at nominal.
    """

    id: str
    members: tuple[tuple[Parameter, int], ...]

    @property
    def low(self) -> float:
        return -1.0 if any(_moves(parameter, -direction) for parameter, direction in self.members) else 0.0

    @property
    def high(self) -> float:
        return 1.0 if any(_moves(parameter, direction) for parameter, direction in self.members) else 0.0

    def clip(self, coordinate: float) -> float:
        return min(max(coordinate, self.low), self.high)


def _moves(parameter: Parameter, direction: int) -> bool:
    return parameter.nominal != (parameter.high if direction > 0 else parameter.low)


def _value_at(parameter: Parameter, coordinate: float) -> float:
    bound, weight = parameter.high if coordinate > 0 else parameter.low, abs(coordinate)
    if weight == 1:
        return bound
    if parameter.scale == "log":
        return parameter.nominal * (bound / parameter.nominal) ** weight
    return parameter.nominal + weight * (bound - parameter.nominal)


def replaced(values: tuple[float, ...], index: int, value: float) -> tuple[float, ...]:
    """The same position or levels with another value in one place."""
    return (*values[:index], value, *values[index + 1:])


def interpolate(curve: Sequence[Sequence[float]], x: float) -> float:
    """Read a curve between its points; a value outside them is refused."""
    if not curve[0][0] <= x <= curve[-1][0]:
        raise ValueError(f"{x:g} is outside the supplied curve, {curve[0][0]:g} to {curve[-1][0]:g}")
    index = max(1, bisect_left(curve, x, key=lambda point: point[0]))
    (left, low), (right, high) = curve[index - 1], curve[index]
    return low + (high - low) * (x - left) / (right - left)


def _quantile(parameter: Parameter, share: float) -> float:
    """The value below which this share of the parameter's declared distribution lies."""
    low, nominal, high = parameter.low, parameter.nominal, parameter.high
    distribution = parameter.distribution
    if distribution.kind == "quantiles":
        return interpolate(distribution.quantiles, share)
    if distribution.kind == "uniform":
        return low + share * (high - low)
    if distribution.kind == "triangular":
        rising = (nominal - low) / (high - low)
        if share <= rising:
            return low + (share * (high - low) * (nominal - low)) ** 0.5
        return high - ((1 - share) * (high - low) * (high - nominal)) ** 0.5
    normal = NormalDist(nominal, distribution.deviation)
    below, above = normal.cdf(low), normal.cdf(high)
    return min(max(normal.inv_cdf(below + share * (above - below)), low), high)


def _resolves(parameter: Parameter) -> bool:
    """Whether floating point can tell values of the parameter's declared distribution apart."""
    if parameter.distribution.kind == "normal":
        normal = NormalDist(parameter.nominal, parameter.distribution.deviation)
        if normal.cdf(parameter.high) - normal.cdf(parameter.low) < _LEAST_SHARE:
            return False
    lower, median, upper = (_quantile(parameter, share) for share in (0.25, 0.5, 0.75))
    return lower < median < upper


class Space:
    """Maps positions on the independent axes to complete parameter vectors and dependent values."""

    def __init__(self, plan: Plan):
        parameters = {parameter.id: parameter for parameter in plan.parameters}
        grouped = {member for group in plan.correlations for member in (*group.together, *group.opposed)}
        groups = [Axis(group.id, (*((parameters[name], 1) for name in group.together),
                                  *((parameters[name], -1) for name in group.opposed)))
                  for group in plan.correlations]
        single = [Axis(name, ((parameter, 1),)) for name, parameter in parameters.items() if name not in grouped]
        # In the order of their names, so that a study does not depend on the order in which its inputs are declared.
        self.axes: tuple[Axis, ...] = tuple(sorted((*single, *groups), key=lambda axis: axis.id))
        self.plan = plan
        self._check_curves()
        self._check_distributions()
        broken = self.violated(self.values(self.vector(self.nominal)))
        if broken:
            raise ValueError(f"the nominal values break the ordering of {broken[0].lower} below {broken[0].upper}")
        self._axes_behind = {parameter.id: frozenset((index,)) for index, axis in enumerate(self.axes)
                             for parameter, _ in axis.members}
        for derived in plan.derived:
            self._axes_behind[derived.id] = frozenset().union(
                *(self._axes_behind[name] for name in derived.inputs))

    @property
    def nominal(self) -> Position:
        return (0.0,) * len(self.axes)

    @property
    def undistributed(self) -> tuple[str, ...]:
        """The parameters without a declared distribution, which rule out any probability."""
        return tuple(parameter.id for parameter in self.plan.parameters if parameter.distribution is None)

    def vector(self, position: Position) -> Vector:
        return self._in_declared_order({
            parameter.id: _value_at(parameter, direction * coordinate)
            for axis, coordinate in zip(self.axes, position, strict=True) for parameter, direction in axis.members})

    def vector_at_shares(self, shares: Sequence[float]) -> Vector:
        """The vector whose members lie at these shares of their distributions, one share per axis."""
        return self._in_declared_order({
            parameter.id: _quantile(parameter, share if direction > 0 else 1 - share)
            for axis, share in zip(self.axes, shares, strict=True) for parameter, direction in axis.members})

    def values(self, vector: Mapping[str, float]) -> Vector:
        """Add the derived values to a vector of independent parameters."""
        values = dict(vector)
        for derived in self.plan.derived:
            values[derived.id] = (interpolate(derived.curve, values[derived.of])
                                  * (values[derived.times] if derived.times else 1.0)
                                  + (values[derived.plus] if derived.plus else 0.0))
        return values

    def axes_behind(self, name: str) -> set[int]:
        """The axes that a parameter or derived value depends on."""
        if name not in self._axes_behind:
            raise StopIteration
        return set(self._axes_behind[name])

    def derived(self, vector: Mapping[str, float]) -> Vector:
        """Only the values that follow from a vector."""
        return {name: value for name, value in self.values(vector).items() if name not in vector}

    def contains(self, position: Position) -> bool:
        """Whether a position lies inside the box and the orderings allow it."""
        return (all(axis.low <= coordinate <= axis.high for axis, coordinate in zip(self.axes, position, strict=True))
                and not self.violated(self.values(self.vector(position))))

    def violated(self, values: Mapping[str, float]) -> list[Ordering]:
        return [ordering for ordering in self.plan.orderings
                if values[ordering.lower] + ordering.gap > values[ordering.upper]]

    def admit(self, position: Position) -> list[Position]:
        """The position itself, or the nearest admissible ones along the axes that break an ordering."""
        found, open_ends = [], [position]
        for _ in range(len(self.plan.orderings) + 1):
            candidates, open_ends = open_ends, []
            for candidate in candidates:
                broken = self.violated(self.values(self.vector(candidate)))
                if not broken:
                    found.append(candidate)
                    continue
                axes = sorted(self.axes_behind(broken[0].lower) | self.axes_behind(broken[0].upper))
                moved = (self._slide(candidate, axis, broken[0]) for axis in axes)
                open_ends += [end for end in moved if end is not None]
        return list(dict.fromkeys(found))

    def _check_curves(self) -> None:
        """Refuse a derived curve that some input of the study could leave."""
        ranges = {parameter.id: (parameter.low, parameter.high) for parameter in self.plan.parameters}
        for derived in self.plan.derived:
            low, high = ranges[derived.of]
            if not derived.curve[0][0] <= low <= high <= derived.curve[-1][0]:
                raise ValueError(f"{derived.id}: the curve does not cover {derived.of} from {low:g} to {high:g}")
            results = [interpolate(derived.curve, low), interpolate(derived.curve, high),
                       *(result for condition, result in derived.curve if low < condition < high)]
            products = [result * factor for result in (min(results), max(results))
                        for factor in (ranges[derived.times] if derived.times else (1.0,))]
            least, most = ranges[derived.plus] if derived.plus else (0.0, 0.0)
            ranges[derived.id] = (min(products) + least, max(products) + most)
            if not all(map(isfinite, ranges[derived.id])):
                raise ValueError(f"{derived.id} can become too large for floating point")

    def _check_distributions(self) -> None:
        """Refuse a distribution that would give nearly the same value for every share. Declared quantiles may do that."""
        for parameter in self.plan.parameters:
            distribution = parameter.distribution
            if distribution is not None and distribution.kind != "quantiles" and not _resolves(parameter):
                raise ValueError(f"{parameter.id}: floating point cannot resolve its {distribution.kind} distribution "
                                 f"between {parameter.low:g} and {parameter.high:g}")

    def _in_declared_order(self, vector: Vector) -> Vector:
        return {parameter.id: vector[parameter.id] for parameter in self.plan.parameters}

    def _slide(self, position: Position, axis: int, ordering: Ordering) -> Position | None:
        """Move one coordinate just far enough to satisfy an ordering, if that is possible."""

        def moved(coordinate: float) -> Position:
            return (*position[:axis], coordinate, *position[axis + 1:])

        def holds(coordinate: float) -> bool:
            return ordering not in self.violated(self.values(self.vector(moved(coordinate))))

        ends = [end for end in (self.axes[axis].low, self.axes[axis].high) if holds(end)]
        if not ends:
            return None
        inside, outside = min(ends, key=lambda end: abs(end - position[axis])), position[axis]
        for _ in range(_BISECTIONS):
            middle = (inside + outside) / 2
            inside, outside = (middle, outside) if holds(middle) else (inside, middle)
        return moved(inside)
