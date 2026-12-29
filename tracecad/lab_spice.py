"""Bounded passive network simulation for the lab."""

import math
import re

from tracecad import simulation

_VALUE = re.compile(
    r"^\s*([+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(meg|[kmunp])?\s*(ohms?|Ω|F)?\s*$",
    re.IGNORECASE,
)
_MULTIPLIERS = {"": 1, "k": 1e3, "meg": 1e6, "m": 1e-3, "u": 1e-6, "n": 1e-9, "p": 1e-12}
_MIN_RELATIVE_PIVOT = 1e-12


class _NumericalError(ArithmeticError):
    """The fallback cannot reliably solve the assembled system."""


def _value(raw: object, kind: str) -> float:
    if isinstance(raw, str):
        match = _VALUE.fullmatch(raw)
        if not match:
            raise ValueError("unsupported component value")
        number, suffix, unit = match.groups()
        if unit and (unit.lower() == "f") != (kind == "C"):
            raise ValueError("component value has the wrong unit")
        # Uppercase M is often mistaken for mega; SPICE means milli.
        if suffix == "M":
            raise ValueError("ambiguous M suffix; use Meg or m")
        raw = float(number) * _MULTIPLIERS[(suffix or "").lower()]
    limits = (1e-15, 1e3) if kind == "C" else (1e-3, 1e12)
    return simulation._number(raw, "component value", *limits)


def _network(design: dict, settings: dict) -> tuple[list, list, dict]:
    if not isinstance(design, dict) or not isinstance(settings, dict):
        raise ValueError("design and settings must be objects")  # noqa: TRY004 - invalid JSON input
    components = design.get("components")
    if isinstance(components, list):
        components = [part for part in components if not isinstance(part, dict) or part.get("assembly") != "board-only"]
    if not isinstance(components, list) or not 1 <= len(components) <= 64:
        raise ValueError("expected 1 to 64 components")
    supply = simulation._net(settings.get("supply"))
    output = simulation._net(settings.get("output"))
    if supply == "GND":
        raise ValueError("supply cannot be ground")
    mode = settings.get("mode")
    if mode not in ("op", "dc", "tran"):
        raise ValueError("unsupported mode")
    simulation._number(settings.get("voltage"), "voltage", 0.001, 1000)
    if mode == "tran":
        simulation._number(settings.get("duration_s"), "duration_s", 1e-9, 1000)
    refs = set()
    nodes = set()
    resistive = {}
    normalized = []
    edges = []
    for part in components:
        if not isinstance(part, dict):
            raise ValueError("invalid component")  # noqa: TRY004 - invalid JSON input
        ref = part.get("ref")
        if not isinstance(ref, str) or not re.fullmatch(r"[RC][0-9]+", ref) or ref in refs:
            raise ValueError(f"{ref!r}: only unique resistor and capacitor references are supported")
        refs.add(ref)
        pins = part.get("pins")
        if not isinstance(pins, dict) or set(pins) != {"1", "2"}:
            raise ValueError(f"{ref}: component must have exactly pins 1 and 2")
        try:
            a, b = (simulation._net(pins[pin]) for pin in ("1", "2"))
        except ValueError as error:
            raise ValueError(f"{ref}: {error}") from error
        if a == b:
            raise ValueError(f"{ref}: component terminals must connect to different nets")
        try:
            value = _value(part.get("value"), ref[0])
        except ValueError as error:
            raise ValueError(f"{ref}: {error}") from error
        nodes.update((a, b))
        edges.append((ref[0], a, b, value))
        normalized.append({"ref": ref, "pins": pins, "value": value})
        if ref[0] == "R":
            resistive.setdefault(a, set()).add(b)
            resistive.setdefault(b, set()).add(a)
    if supply not in nodes or output not in nodes:
        raise ValueError("supply and output must be connected to the network")
    reachable = {"GND", supply}
    pending = list(reachable)
    while pending:
        for node in resistive.get(pending.pop(), ()):
            if node not in reachable:
                reachable.add(node)
                pending.append(node)
    if not nodes <= reachable:
        raise ValueError(f"floating nets: {', '.join(sorted(nodes - reachable))}; each needs a resistive DC path")
    return edges, sorted(nodes - {"GND", supply}), {"components": normalized}


def validate_network(design: dict, settings: dict) -> None:
    """Validate a passive network without invoking a simulation backend."""
    _network(design, settings)


def _solve(matrix: list[list[float]], rhs: list[float]) -> list[float]:
    size = len(rhs)
    scales = [max(map(abs, row), default=0.0) for row in matrix]
    for column in range(size):
        pivot = max(range(column, size), key=lambda row: abs(matrix[row][column]) / scales[row] if scales[row] else 0)
        if not scales[pivot] or abs(matrix[pivot][column]) <= _MIN_RELATIVE_PIVOT * scales[pivot]:
            raise _NumericalError("numerically singular or ill-conditioned system")
        matrix[column], matrix[pivot] = matrix[pivot], matrix[column]
        rhs[column], rhs[pivot] = rhs[pivot], rhs[column]
        scales[column], scales[pivot] = scales[pivot], scales[column]
        for row in range(column + 1, size):
            factor = matrix[row][column] / matrix[column][column]
            for index in range(column, size):
                matrix[row][index] -= factor * matrix[column][index]
            rhs[row] -= factor * rhs[column]
    result = [0.0] * size
    for row in range(size - 1, -1, -1):
        result[row] = (rhs[row] - sum(matrix[row][j] * result[j] for j in range(row + 1, size))) / matrix[row][row]
        if not math.isfinite(result[row]):
            raise _NumericalError("non-finite numerical solution")
    return result


def _step(edges: list, nodes: list, fixed: dict, previous: dict, timestep: float | None) -> dict:
    indices = {node: index for index, node in enumerate(nodes)}
    matrix = [[0.0] * len(nodes) for _ in nodes]
    rhs = [0.0] * len(nodes)
    for kind, a, b, value in edges:
        if kind == "C" and timestep is None:
            continue
        conductance = 1 / value if kind == "R" else value / timestep
        history = conductance * (previous.get(a, 0) - previous.get(b, 0)) if kind == "C" else 0
        for node, other, sign in ((a, b, 1), (b, a, -1)):
            if node not in indices:
                continue
            row = indices[node]
            matrix[row][row] += conductance
            rhs[row] += sign * history
            if other in indices:
                matrix[row][indices[other]] -= conductance
            else:
                rhs[row] += conductance * fixed[other]
    return fixed | dict(zip(nodes, _solve(matrix, rhs), strict=True))


def _fallback(edges: list, nodes: list, settings: dict) -> list[dict]:
    mode = settings["mode"]
    supply, output = settings["supply"], settings["output"]
    voltage = settings["voltage"]
    count = 1 if mode == "op" else 201
    duration = settings.get("duration_s", 0)
    previous = {}
    points = []
    for index in range(count):
        x = 0 if mode == "op" else index * (duration if mode == "tran" else voltage) / 200
        if mode == "tran" and index == 0:
            measured = 0.0
        else:
            source = x if mode == "dc" else voltage
            previous = _step(edges, nodes, {"GND": 0.0, supply: source}, previous, duration / 200 if mode == "tran" else None)
            measured = previous[output]
        points.append({"x": x, "voltage_v": measured})
    return points


def run_passive(design: dict, settings: dict) -> dict:
    """Run a validated passive simulation, using a bounded local fallback."""
    edges, nodes, normalized = _network(design, settings)
    result = simulation.analyze(normalized, settings)
    engine = "ngspice"
    limitations = []
    if result["status"] == "unavailable" and result.get("reason") == "ngspice not installed":
        engine = "Python nodal analysis"
        try:
            points = _fallback(edges, nodes, settings)
        except _NumericalError as error:
            return {
                "status": "unavailable", "engine": engine, "axis": "s" if settings["mode"] == "tran" else "V",
                "x": [], "traces": [], "checks": [], "limitations": [str(error)], "events": [],
            }
        limitations = ["Transient uses backward Euler with 200 fixed steps and initially uncharged capacitors."]
    elif result["status"] == "unavailable":
        return {
            "status": "unavailable", "engine": engine, "axis": "s" if settings["mode"] == "tran" else "V",
            "x": [], "traces": [], "checks": [], "limitations": [result["reason"]], "events": [],
        }
    else:
        points = result["points"]
    return {
        "status": "simulated", "engine": engine, "axis": "s" if settings["mode"] == "tran" else "V",
        "x": [settings["voltage"]] if settings["mode"] == "op" else [point["x"] for point in points],
        "traces": [{"name": settings["output"], "unit": "V", "values": [point["voltage_v"] for point in points]}],
        "checks": [], "limitations": limitations, "events": [],
    }
