"""How the eddy currents answer to changing circuit currents, at every frequency and moment.

With the circuit's currents i(t) the eddies follow R x + M dx/dt = -b di/dt. A few solutions of (R + s M) x = b at real rates s
span a small space (rational Krylov subspace). In it the system falls apart into decays with one time constant each, which
have a closed form between two samples. No periodic record, no resampling and no interpolation between frequencies.
"""

import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import pairwise

import numpy as np
from scipy import linalg

from .crew import side_by_side
from .induction import Eddies

_ENOUGH = 0.035  # Change of the answer below which no more rates are added. What remains is less than half of it.
MOST_RATES = 17
_ROWS = 20_000  # Unknown currents whose values exist in full precision at the same time.
_TOLERANCE = 1e-2  # Of one solution.
_NEW = 1e-5  # Share of a solution below which it adds nothing to the space.


@dataclass(frozen=True)
class Response:
    """Eddies x(t) = shapes @ z(t), where every z decays with its time constant and is pushed by di/dt through `push`."""

    shapes: np.ndarray
    seconds: np.ndarray
    push: np.ndarray
    error: float
    rates: tuple[float, ...]

    def over_time(self, seconds: np.ndarray, currents: np.ndarray) -> np.ndarray:
        """z at every moment for currents [pattern, moment] that change evenly from sample to sample."""
        steps = np.diff(seconds)
        result = np.zeros((len(self.seconds), len(seconds)))
        slopes = -self.push @ (np.diff(currents, axis=1) / np.maximum(steps, 1e-300))
        kept = np.exp(-steps[None] / self.seconds[:, None])
        added = (1 - kept) * slopes
        value = np.zeros(len(self.seconds))
        for moment in range(len(steps)):
            value = kept[:, moment] * value + added[:, moment]
            result[:, moment + 1] = value
        return result

    def at_frequencies(self, hertz: np.ndarray, currents: np.ndarray) -> np.ndarray:
        """Complex z for complex currents [pattern, frequency]."""
        rate = 2j * math.pi * hertz
        return -(self.push @ (rate * currents)) / (1 + rate * self.seconds[:, None])


def respond(eddies: Eddies, linked: np.ndarray, lowest: float, highest: float, progress: Callable[[float], None] = lambda share: None) -> Response:
    """`linked` holds the flux through every unknown for each pattern of currents; the rates span the record's, in 1 / s.

    Rates are added halfway between all known ones until the answer at the frequencies between them settles. The last
    change is the error: the answer that remains is closer than that.
    """
    space = _Space(eddies, linked)
    if not linked.any():
        return space.response(0.0)
    rates = [lowest, math.sqrt(lowest * highest), highest]
    for rate in rates:
        space.extend(rate)
        progress(len(space.rates) / MOST_RATES)
    error, before = 1.0, space.count
    while len(rates) < MOST_RATES:
        between = [math.sqrt(low * high) for low, high in pairwise(rates)]
        for rate in between:
            space.extend(rate)
            progress(len(space.rates) / MOST_RATES)
        rates = sorted([*rates, *between])
        error, before = space.change_since(before, between), space.count
        if error <= _ENOUGH:
            break
    return space.response(error)


def respond_at(eddies: Eddies, linked: np.ndarray, rates: tuple[float, ...], known: Response) -> Response:
    """The answer near a few given rates. The solutions of a known response are a good start for other patterns."""
    space = _Space(eddies, linked, known)
    for rate in rates:
        space.extend(rate)
    return space.response(0.0)


class _Vectors:
    """Vectors over all unknowns, row by row in single precision, as the blocks in which they came. One array would be copied as
    it grows."""

    def __init__(self) -> None:
        self._blocks: list[np.ndarray] = []

    def append(self, block: np.ndarray) -> None:
        self._blocks.append(block.astype(np.float32))

    def part(self, unknowns: slice) -> np.ndarray:
        """All vectors [vector, unknown] at some of the unknowns, in full precision."""
        return np.concatenate([block[:, unknowns] for block in self._blocks]).astype(float)


class _Space:
    def __init__(self, eddies: Eddies, linked: np.ndarray, known: Response | None = None):
        self._eddies, self._linked, self._known = eddies, linked, known
        self.rates: list[float] = []
        self.count = 0
        self._basis, self._resistive, self._inductive = _Vectors(), _Vectors(), _Vectors()

    def extend(self, rate: float) -> None:
        """Add the solutions at a rate."""
        self.rates.append(rate)
        targets = rate * self._linked[:, np.abs(self._linked).max(axis=0) > 0]
        starts = self._predicted(rate, targets)
        exact = self._eddies.solve(rate, targets, starts, _TOLERANCE)
        energies = np.sqrt(np.maximum(np.einsum("ij,ij->j", exact, targets), 1e-300))
        self._add((exact - starts if self.count else exact).T, rate, energies)

    def change_since(self, count: int, frequencies: list[float]) -> float:
        """The largest change of the strongest current at these angular frequencies since the space had `count` directions."""
        pattern = int(np.abs(self._linked).max(axis=0).argmax())
        ohm, henry = self._products(self._resistive), self._products(self._inductive)
        pushed = self._summed(lambda rows: self._basis.part(rows) @ self._linked[rows, pattern])

        def change(frequency: float) -> float:
            now, former = (np.zeros(self.count, complex) for _ in range(2))
            for answer, size in ((now, self.count), (former, count)):
                answer[:size] = np.linalg.solve((ohm + 1j * frequency * henry)[:size, :size], -1j * frequency * pushed[:size])
            sizes = [math.hypot(*(float(np.linalg.norm(self._eddies.currents(self._mixed(part)))) for part in (mixture.real, mixture.imag)))
                     for mixture in (now - former, now)]
            return sizes[0] / max(sizes[1], 1e-300)

        return max(side_by_side(change, frequencies), default=0.0)

    def _predicted(self, rate: float, targets: np.ndarray) -> np.ndarray:
        if not self.count:
            if self._known is None:
                return np.zeros(targets.shape)
            shapes = self._known.shapes
            return shapes @ (shapes.T @ targets / (1 + rate * self._known.seconds)[:, None])
        matrix = self._products(self._resistive) + rate * self._products(self._inductive)
        met = self._summed(lambda rows: self._basis.part(rows) @ targets[rows])
        return self._mixed(linalg.solve((matrix + matrix.T) / 2, met, assume_a="pos"))

    def _add(self, news: np.ndarray, rate: float, energies: np.ndarray) -> None:
        """Take directions [direction, unknown] into the space, scaled to unit resistance, except those that are no more than
        rounding."""
        resistive, inductive = self._images(news)
        sizes = np.sqrt(np.maximum(np.einsum("ij,ij->i", news, resistive + rate * inductive), 0.0))
        kept = sizes > _NEW * energies
        if not kept.any():
            return
        news, resistive = news[kept], resistive[kept]
        del inductive
        for _ in range(2):
            if self.count:
                shares = self._summed(lambda rows, news=news: self._resistive.part(rows) @ news[:, rows].T)
                for rows, known, pushed in side_by_side(lambda rows, shares=shares: (rows, shares.T @ self._basis.part(rows), shares.T @ self._resistive.part(rows)),
                                                        self._portions()):
                    news[:, rows] -= known
                    resistive[:, rows] -= pushed
            for index in range(1, len(news)):
                for other in range(index):
                    share = resistive[other] @ news[index] / max(resistive[other] @ news[other], 1e-300)
                    news[index] -= share * news[other]
                    resistive[index] -= share * resistive[other]
        resistive, inductive = self._images(news)
        lengths = np.sqrt(np.maximum(np.einsum("ij,ij->i", news, resistive), 1e-300))[:, None]
        for vectors, block in ((self._basis, news), (self._resistive, resistive), (self._inductive, inductive)):
            vectors.append(block / lengths)
        self.count += len(news)

    def _images(self, directions: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Resistance and inductance times every direction."""
        pairs = side_by_side(lambda direction: (self._eddies.resistive(direction), self._eddies.inductive(direction)), directions,
                             self._eddies.part_bytes)
        resistive, inductive = zip(*pairs)
        return np.stack(resistive), np.stack(inductive)

    def response(self, error: float) -> Response:
        if not self.count:
            count = self._linked.shape[1]
            return Response(np.zeros((self._eddies.unknowns, 0)), np.zeros(0), np.zeros((0, count)), 0.0, tuple(self.rates))
        ohm, henry = self._products(self._resistive), self._products(self._inductive)
        seconds, turn = linalg.eigh((henry + henry.T) / 2, (ohm + ohm.T) / 2)
        del self._resistive, self._inductive  # The answer needs as much room as one of them.
        shapes = self._mixed(turn, np.float32)
        push = self._summed(lambda rows: turn.T @ (self._basis.part(rows) @ self._linked[rows]))
        return Response(shapes, np.maximum(seconds, 1e-15), push, error, tuple(self.rates))

    def _mixed(self, weights: np.ndarray, kind: type = float) -> np.ndarray:
        """Mixtures of the directions [unknown, mixture], or a single one [unknown]."""
        result = np.empty((self._eddies.unknowns, *weights.shape[1:]), kind)

        def fill(rows: slice) -> None:
            result[rows] = self._basis.part(rows).T @ weights

        list(side_by_side(fill, self._portions()))
        return result

    def _products(self, images: _Vectors) -> np.ndarray:
        """Every direction times every image."""
        return self._summed(lambda rows: self._basis.part(rows) @ images.part(rows).T)

    def _summed(self, over: Callable[[slice], np.ndarray]) -> np.ndarray:
        """The sum of the results for portions of the unknowns: all of them at once in full precision would fill the memory."""
        return sum(side_by_side(over, self._portions()))

    def _portions(self) -> Iterator[slice]:
        return (slice(first, first + _ROWS) for first in range(0, self._eddies.unknowns, _ROWS))
