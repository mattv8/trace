"""The first instant of a linear circuit, exact and without a circuit simulator.

At time 0+ a capacitor still has the voltage it starts with, and a coil that starts empty carries no current. Between
them the nets take the voltages at which no current is left over, also not in the next moment: through a coil it grows
as V/L. So a coil is a conductance h/L with h towards zero. Fractions keep every digit, however small h is.
"""

from collections.abc import Iterable
from fractions import Fraction
from typing import NamedTuple

GROUND = "0"
_INSTANT_S = Fraction(1, 10**30)


class Element(NamedTuple):
    """`kind` is resistor, coil, voltage (a source, or a capacitor with its start) or current, from `first` to `second`."""

    kind: str
    first: str
    second: str
    value: float


def voltages(elements: Iterable[Element]) -> dict[str, float]:
    """The voltage of every node against ground at time 0+. A ValueError tells that the circuit leaves one of them open."""
    elements = list(elements)
    nodes = sorted({node for item in elements for node in (item.first, item.second)} - {GROUND})
    fixed = [item for item in elements if item.kind == "voltage"]
    size, place = len(nodes) + len(fixed), {node: row for row, node in enumerate(nodes)}
    rows = [[Fraction(0)] * (size + 1) for _ in range(size)]
    for item in elements:
        ends = [(place[node], sign) for node, sign in ((item.first, 1), (item.second, -1)) if node != GROUND]
        if item.kind == "current":
            for row, sign in ends:
                rows[row][size] -= sign * Fraction(item.value)
        elif item.kind != "voltage":
            conductance = 1 / Fraction(item.value) if item.kind == "resistor" else _INSTANT_S / Fraction(item.value)
            for row, sign in ends:
                for column, other in ends:
                    rows[row][column] += sign * other * conductance
    for number, item in enumerate(fixed, len(nodes)):
        rows[number][size] = Fraction(item.value)
        for node, sign in ((item.first, 1), (item.second, -1)):
            if node != GROUND:
                rows[number][place[node]] += sign
                rows[place[node]][number] += sign
    return dict(zip(nodes, map(float, _solved(rows)), strict=False))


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
