"""The admissible inputs of a study: independent axes, dependent values and orderings."""

from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from statistics import NormalDist

from ..study_contracts import Ordering, Parameter, Plan

Position = tuple[float, ...]
Vector = dict[str, float]
_BISECTIONS = 48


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


class Space:
    """Maps positions on the independent axes to complete parameter vectors and dependent values."""

    def __init__(self, plan: Plan):
        parameters = {parameter.id: parameter for parameter in plan.parameters}
        grouped = {member for group in plan.correlations for member in (*group.together, *group.opposed)}
        groups = [Axis(group.id, (*((parameters[name], 1) for name in group.together),
                                  *((parameters[name], -1) for name in group.opposed)))
                  for group in plan.correlations]
        single = [Axis(name, ((parameter, 1),)) for name, parameter in parameters.items() if name not in grouped]
        self.axes: tuple[Axis, ...] = (*single, *groups)
        self.plan = plan
        self._axis_of = {parameter.id: index for index, axis in enumerate(self.axes) for parameter, _ in axis.members}
        self._check_curves()
        broken = self.violated(self.values(self.vector(self.nominal)))
        if broken:
            raise ValueError(f"the nominal values break the ordering of {broken[0].lower} below {broken[0].upper}")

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
            result = interpolate(derived.curve, values[derived.of])
            values[derived.id] = result * (values[derived.times] if derived.times else 1.0)
        return values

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
                axes = sorted(self._axes_behind(broken[0].lower) | self._axes_behind(broken[0].upper))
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
            ranges[derived.id] = (min(products), max(products))

    def _in_declared_order(self, vector: Vector) -> Vector:
        return {parameter.id: vector[parameter.id] for parameter in self.plan.parameters}

    def _axes_behind(self, name: str) -> set[int]:
        """The axes that a parameter or derived value depends on."""
        if name in self._axis_of:
            return {self._axis_of[name]}
        derived = next(item for item in self.plan.derived if item.id == name)
        return set().union(*(self._axes_behind(source) for source in (derived.of, derived.times) if source))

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
