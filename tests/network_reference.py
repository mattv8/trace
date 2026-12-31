"""A linear circuit integrator for checking extracted networks. It shares no code with the deck compiler or ngspice.

Elements add to equations E dx/dt + F x = b(t) over node voltages and branch currents. Radau IIA with two stages
integrates them: third order, and strongly damped for modes faster than the step.
"""

from collections.abc import Callable

import numpy as np

GROUND = "0"

Drive = Callable[[np.ndarray], np.ndarray]


def ramps(*points: tuple[float, float]) -> Drive:
    """A piecewise linear signal through (time, value)."""
    times, values = zip(*points)
    return lambda time: np.interp(time, times, values)


class Circuit:
    """Equations named after their unknowns: a current balance per node, a voltage balance per branch."""

    def __init__(self):
        self._rates: dict[tuple[str, str], float] = {}
        self._values: dict[tuple[str, str], float] = {}
        self._drives: list[tuple[str, float, Drive]] = []

    def resistor(self, first: str, second: str, ohm: float) -> None:
        self._across(self._values, first, second, 1 / ohm)

    def capacitor(self, first: str, second: str, farad: float) -> None:
        self._across(self._rates, first, second, farad)

    def demand(self, node: str, amperes: Drive) -> None:
        """A load that draws this current from a node to ground."""
        self._drives.append((node, -1.0, amperes))

    def source(self, node: str, volts: Drive, ohm: float, henry: float = 0.0) -> None:
        """A supply from ground through resistance and inductance."""
        current = f"supply({node})"
        self._branch(current, GROUND, node)
        self._add(self._values, current, current, ohm)
        self._add(self._rates, current, current, henry)
        self._drives.append((current, 1.0, volts))

    def network(self, entry: dict) -> None:
        """An extracted interconnect. Damping carries what a branch's current exceeds its magnetizing current by."""
        ohm = {(branch["id"], branch["id"]): branch["resistance_ohm"] for branch in entry["branches"]}
        henry = {(branch["id"], branch["id"]): branch.get("inductance_h") or 0.0 for branch in entry["branches"]}
        damping = {branch["id"]: branch.get("damping_ohm") for branch in entry["branches"]}
        for item in entry.get("couplings", []):
            for pair in ((item["first"], item["second"]), (item["second"], item["first"])):
                ohm[pair], henry[pair] = item.get("resistance_ohm") or 0.0, item.get("inductance_h") or 0.0
        for branch in entry["branches"]:
            self._branch(f"i({branch['id']})", branch["start"], branch["end"])
        for name, loss in damping.items():
            self._add(self._values, f"flux({name})", f"i({name})", -(loss or 1.0))
            self._add(self._values, f"flux({name})", f"flux({name})", loss or 1.0)
        for (name, other), value in ohm.items():
            self._add(self._values, f"i({name})", f"i({other})", value)
        for (name, other), value in henry.items():
            self._add(self._rates, f"i({name})", f"flux({other})", value)
            if damping[name]:
                self._add(self._rates, f"flux({name})", f"flux({other})", value)
        for shunt in entry["shunts"]:
            self.capacitor(shunt["node"], GROUND, shunt["capacitance_f"])

    def run(self, stop: float, step: float, settled: bool = False) -> tuple[np.ndarray, dict[str, np.ndarray]]:
        """Every unknown over time, starting discharged or from the direct-current state."""
        names = sorted({name for pair in (*self._rates, *self._values) for name in pair})
        index = {name: position for position, name in enumerate(names)}
        rates, values = (self._matrix(entries, index) for entries in (self._rates, self._values))
        size, times = len(names), np.arange(round(stop / step) + 1) * step
        weights = np.array([[5 / 12, -1 / 12], [3 / 4, 1 / 4]]) * step
        stages = np.stack([self._driven(times + share * step, index) for share in (1 / 3, 1.0)])
        advance = np.linalg.inv(np.kron(np.eye(2), rates) + np.kron(weights, values))[size:]
        kept = advance @ np.vstack([rates, rates])
        pushed = np.einsum("ij,jtk->tik", weights, stages).reshape(len(times), 2 * size) @ advance.T
        states = np.zeros((len(times), size))
        if settled:
            states[0] = np.linalg.solve(values, self._driven(times[:1], index)[0])
        for position in range(len(times) - 1):
            states[position + 1] = kept @ states[position] + pushed[position]
        return times, {name: states[:, position] for name, position in index.items()}

    def _branch(self, current: str, start: str, end: str) -> None:
        """The current leaves `start` and enters `end`; its voltage balance is drops less the voltage between them."""
        for node, sign in ((start, 1.0), (end, -1.0)):
            self._add(self._values, node, current, sign)
            self._add(self._values, current, node, -sign)

    def _across(self, entries: dict, first: str, second: str, value: float) -> None:
        for one, other in ((first, second), (second, first)):
            self._add(entries, one, one, value)
            self._add(entries, one, other, -value)

    @staticmethod
    def _add(entries: dict, row: str, column: str, value: float) -> None:
        if GROUND not in (row, column):
            entries[row, column] = entries.get((row, column), 0.0) + value

    @staticmethod
    def _matrix(entries: dict, index: dict[str, int]) -> np.ndarray:
        matrix = np.zeros((len(index), len(index)))
        for (row, column), value in entries.items():
            matrix[index[row], index[column]] = value
        return matrix

    def _driven(self, times: np.ndarray, index: dict[str, int]) -> np.ndarray:
        result = np.zeros((len(times), len(index)))
        for name, sign, drive in self._drives:
            result[:, index[name]] += sign * drive(times)
        return result
