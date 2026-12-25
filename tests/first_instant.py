"""The first moments of a linear circuit, without a circuit simulator and without the rules of the start.

A capacitor starts with a voltage that is given, and a coil without current.
"""

from collections.abc import Iterable, Sequence
from fractions import Fraction
from typing import NamedTuple

import numpy

GROUND = "0"
FIRST_STEP_S = Fraction(1, 10**12)
_BEGIN_S, _STEPS_PER_DECADE = 1e-15, 40


class Element(NamedTuple):
    """`kind` is resistor, coil, capacitor, voltage or current, from `first` to `second`. `start` is the voltage of a capacitor."""

    kind: str
    first: str
    second: str
    value: float
    start: float = 0.0


def voltages(elements: Iterable[Element], after_s: Fraction = FIRST_STEP_S) -> dict[str, float]:
    """The voltage of every node against ground so shortly after the start that a coil carries V * after_s / L.

    So a coil is a conductance, and a capacitor still a source. Fractions keep every digit. A ValueError tells that the
    circuit leaves a voltage open.
    """
    now = [Element("voltage", item.first, item.second, item.start) if item.kind == "capacitor"
           else Element("resistor", item.first, item.second, Fraction(item.value) / after_s) if item.kind == "coil" else item for item in elements]
    nodes, rows = _equations(now, Fraction)
    return dict(zip(nodes, map(float, _solved(rows)), strict=False))


def later(elements: Iterable[Element], moments_s: Sequence[float]) -> list[dict[str, float]]:
    """The same at later moments, integrated from coils without current at time zero.

    Implicit Euler, with steps that are a fixed share of the time so far. Two widths of the steps remove its error.
    """
    elements = list(elements)
    wide, narrow = (_integrated(elements, moments_s, count) for count in (_STEPS_PER_DECADE, 2 * _STEPS_PER_DECADE))
    return [{node: 2 * near[node] - far[node] for node in near} for far, near in zip(wide, narrow, strict=True)]


def _integrated(elements: list[Element], moments_s: Sequence[float], steps_per_decade: int) -> list[dict[str, float]]:
    """Over a step, a coil is a resistor beside its current, and a capacitor a resistor beside the current of its charge."""
    others = [item for item in elements if item.kind not in ("coil", "capacitor")]
    states = [(item, 0.0 if item.kind == "coil" else item.start) for item in elements if item.kind in ("coil", "capacitor")]
    time, found = 0.0, []
    for step in range(round(steps_per_decade * numpy.log10(max(moments_s) / _BEGIN_S)) + 1):
        width, time = _BEGIN_S * 10 ** (step / steps_per_decade) - time, _BEGIN_S * 10 ** (step / steps_per_decade)
        now = list(others)
        for item, state in states:
            ohm, amps = (item.value / width, state) if item.kind == "coil" else (width / item.value, -state * item.value / width)
            now += [Element("resistor", item.first, item.second, ohm), Element("current", item.first, item.second, amps)]
        nodes, rows = _equations(now, float)
        volts = dict(zip(nodes, map(float, _balanced(numpy.array(rows))), strict=False)) | {GROUND: 0.0}
        across = [volts[item.first] - volts[item.second] for item, _ in states]
        states = [(item, state + width / item.value * difference if item.kind == "coil" else difference)
                  for (item, state), difference in zip(states, across, strict=True)]
        if any(abs(time / moment - 1) < 1e-6 for moment in moments_s):
            found.append(volts)
    return found


def _equations(elements: list[Element], number: type) -> tuple[list[str], list[list]]:
    """The nodes, and one row for each of them and for each voltage source."""
    nodes = sorted({node for item in elements for node in (item.first, item.second)} - {GROUND})
    fixed = [item for item in elements if item.kind == "voltage"]
    size, place = len(nodes) + len(fixed), {node: row for row, node in enumerate(nodes)}
    rows = [[number(0)] * (size + 1) for _ in range(size)]
    for item in elements:
        ends = [(place[node], sign) for node, sign in ((item.first, 1), (item.second, -1)) if node != GROUND]
        if item.kind == "current":
            for row, sign in ends:
                rows[row][size] -= sign * number(item.value)
        elif item.kind == "resistor":
            for row, sign in ends:
                for column, other in ends:
                    rows[row][column] += sign * other / number(item.value)
    for row, item in enumerate(fixed, len(nodes)):
        rows[row][size] = number(item.value)
        for node, sign in ((item.first, 1), (item.second, -1)):
            if node != GROUND:
                rows[row][place[node]] += sign
                rows[place[node]][row] += sign
    return nodes, rows


def _solved(rows: list[list[Fraction]]) -> list[Fraction]:
    size = len(rows)
    for column in range(size):
        pivot = next((row for row in range(column, size) if rows[row][column]), None)
        if pivot is None:
            raise ValueError("the circuit leaves a voltage open")
        rows[column], rows[pivot] = rows[pivot], rows[column]
        lead = rows[column][column]
        rows[column] = [value / lead for value in rows[column]]
        for row in range(size):
            if row != column and rows[row][column]:
                factor = rows[row][column]
                rows[row] = [value - factor * above for value, above in zip(rows[row], rows[column], strict=True)]
    return [row[-1] for row in rows]


def _balanced(rows: numpy.ndarray) -> numpy.ndarray:
    """The solution with every row and column scaled by its node, whose conductances lie many powers of ten apart."""
    scale = 1 / numpy.sqrt(numpy.where(numpy.diag(rows) > 0, numpy.diag(rows), 1.0))
    return scale * numpy.linalg.solve(scale[:, None] * rows[:, :-1] * scale, scale * rows[:, -1])
