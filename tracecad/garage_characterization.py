"""Externally supplied, condition-bound model inputs; never qualification evidence."""

from dataclasses import dataclass
from itertools import pairwise
from math import isfinite

# Axis units are part of the public contract, not inferred from source text.
_CONDITIONS = {
    "capacitance_ratio": {"bias_v", "temperature_c"},
    "efficiency": {"input_v", "output_v", "load_a", "temperature_c"},
    "mux_hysteresis": {"supply_v", "temperature_c"},
    "gpio_r": {"supply_v", "current_a", "temperature_c", "drive_strength"},
    "feed_r": {"temperature_c"},
}
_UNITS = {"capacitance_ratio": "ratio", "efficiency": "ratio",
          "mux_hysteresis": "V", "gpio_r": "ohm", "feed_r": "ohm"}
_PART_PREFIX = {"efficiency": "LMR36510", "mux_hysteresis": "TPS2116",
                "gpio_r": "ESP32-MINI-1", "feed_r": "ESP32-MINI-1"}
_KINDS = {"measurement", "datasheet", "estimate", "calculation"}


def _number(value: object) -> bool:
    return type(value) in (int, float) and isfinite(value)


def _valid_condition(name: str, value: float) -> bool:
    if not _number(value):
        return False
    if name == "temperature_c":
        return value > -273.15
    return value >= 0


@dataclass(frozen=True)
class Point:
    condition: float
    value: float
    uncertainty: float


@dataclass(frozen=True)
class RouteIdentity:
    board_sha256: str
    source: tuple[str, str]
    destination: tuple[str, str]


@dataclass(frozen=True)
class Series:
    parameter: str
    ref: str
    mpn: str
    unit: str
    provenance: str
    source: str
    axis: str
    fixed: dict[str, float]
    points: tuple[Point, ...]
    quantity: str | None = None
    route: RouteIdentity | None = None


@dataclass(frozen=True)
class Resolved:
    parameter: str
    ref: str
    value: float
    uncertainty: float
    unit: str
    provenance: str
    source: str
    conditions: dict[str, float]


def resolve(series: Series, design: dict, conditions: dict[str, float]) -> Resolved:
    """Resolve one exact part and operating point, interpolating only the declared axis."""
    parameter = series.parameter
    if parameter not in _CONDITIONS or series.unit != _UNITS[parameter]:
        raise ValueError("unsupported parameter or unit")
    required_quantity = {"mux_hysteresis": "pr1_hysteresis", "gpio_r": "source_resistance"}.get(parameter)
    if required_quantity is not None and series.quantity != required_quantity:
        raise ValueError("explicit matching quantity required")
    if (series.provenance not in _KINDS or not isinstance(series.source, str)
            or not series.source.strip()):
        raise ValueError("explicit provenance and source required")
    if not isinstance(series.ref, str) or not isinstance(series.mpn, str) or not series.mpn:
        raise ValueError("part reference and exact MPN required")
    parts = [p for p in design["components"] if p.get("ref") == series.ref]
    if len(parts) != 1 or parts[0].get("mpn") != series.mpn:
        raise ValueError("characterization does not match the design part")
    if parameter == "capacitance_ratio":
        if not series.ref.startswith("C"):
            raise ValueError("capacitance requires a capacitor reference")
    elif not series.mpn.startswith(_PART_PREFIX[parameter]):
        raise ValueError("part is not applicable to parameter")
    if (series.axis not in _CONDITIONS[parameter]
            or set(series.fixed) != _CONDITIONS[parameter] - {series.axis}
            or set(conditions) != _CONDITIONS[parameter]
            or any(not _valid_condition(k, v) for k, v in conditions.items())
            or any(not _valid_condition(k, v) for k, v in series.fixed.items())
            or any(conditions[k] != v for k, v in series.fixed.items())):
        raise ValueError("operating conditions do not match")
    points = series.points
    if not points or any(not _valid_condition(series.axis, p.condition)
                         or not all(_number(v) for v in (p.value, p.uncertainty))
                         for p in points):
        raise ValueError("invalid points")
    if series.axis == "drive_strength" and len(points) != 1:
        raise ValueError("drive strength is categorical and cannot be interpolated")
    if any(a.condition >= b.condition for a, b in pairwise(points)):
        raise ValueError("points must be strictly ordered")
    for point in points:
        lower, upper = point.value - point.uncertainty, point.value + point.uncertainty
        if not isfinite(lower) or not isfinite(upper) or point.uncertainty < 0 or lower < 0 or (
            parameter in {"capacitance_ratio", "efficiency"} and (lower <= 0 or upper > 1)
        ) or (parameter in {"gpio_r", "feed_r"} and lower <= 0):
            raise ValueError("value or uncertainty outside physical bounds")
    x = conditions[series.axis]
    if not points[0].condition <= x <= points[-1].condition:
        raise ValueError("extrapolation is not supported")
    for point in points:
        if x == point.condition:
            value, uncertainty = point.value, point.uncertainty
            break
    else:
        left, right = next((a, b) for a, b in pairwise(points) if a.condition < x < b.condition)
        fraction = (x - left.condition) / (right.condition - left.condition)
        value = left.value + fraction * (right.value - left.value)
        uncertainty = left.uncertainty + fraction * (right.uncertainty - left.uncertainty)
    return Resolved(parameter, series.ref, value, uncertainty, series.unit,
                    series.provenance, series.source, dict(conditions))


def independent_variants(resolved: dict[str, Resolved], nominal: dict[str, float]) -> list[tuple[str, dict[str, float]]]:
    """One-at-a-time uncertainty bounds, not a joint corner or measurement."""
    if set(resolved) - set(nominal):
        raise ValueError("missing nominal parameter")
    variants = []
    for key, item in resolved.items():
        if nominal[key] != item.value:
            raise ValueError("nominal does not match resolved value")
        for label, value in (("low", item.value - item.uncertainty), ("high", item.value + item.uncertainty)):
            variants.append((f"{key}-{label}", {**nominal, key: value}))
    return variants


def solver_hysteresis(value: float, numerical_floor_v: float) -> tuple[float, str | None]:
    """Report when numerical hysteresis replaces the physical value."""
    if not _number(value) or not _number(numerical_floor_v) or value < 0 or numerical_floor_v <= 0:
        raise ValueError("invalid hysteresis or numerical floor")
    if value < numerical_floor_v:
        return numerical_floor_v, f"Physical hysteresis {value:g} V; solver-only numerical floor {numerical_floor_v:g} V."
    return value, None
