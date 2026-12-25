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

from .induction import Eddies

_ENOUGH = 0.035  # Change of the answer below which no more rates are added. What remains is less than half of it.
_MOST_RATES = 17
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
    error, before = 1.0, len(space.basis)
    while len(rates) < _MOST_RATES:
        between = [math.sqrt(low * high) for low, high in pairwise(rates)]
        for rate in between:
            space.extend(rate)
            progress(len(space.rates) / _MOST_RATES)
        rates = sorted([*rates, *between])
        error, before = space.change_since(before, between), len(space.basis)
        if error <= _ENOUGH:
            break
    return space.response(error)


def respond_at(eddies: Eddies, linked: np.ndarray, rates: tuple[float, ...], known: Response) -> Response:
    """The answer near a few given rates. The solutions of a known response are a good start for other patterns."""
    space = _Space(eddies, linked, known)
    for rate in rates:
        space.extend(rate)
    return space.response(0.0)


def _rows(columns: list[np.ndarray], rows: slice) -> np.ndarray:
    return np.stack([column[rows] for column in columns], axis=1).astype(float)


class _Space:
    def __init__(self, eddies: Eddies, linked: np.ndarray, known: Response | None = None):
        self._eddies, self._linked, self._known = eddies, linked, known
        self.rates: list[float] = []
        self.basis: list[np.ndarray] = []
        self._resistive: list[np.ndarray] = []
        self._inductive: list[np.ndarray] = []

    def extend(self, rate: float) -> None:
        """Add the solutions at a rate."""
        self.rates.append(rate)
        targets = rate * self._linked[:, np.abs(self._linked).max(axis=0) > 0]
        starts = self._predicted(rate, targets)
        exact = self._eddies.solve(rate, targets, starts, _TOLERANCE)
        energies = np.sqrt(np.maximum(np.einsum("ij,ij->j", exact, targets), 1e-300))
        news = exact - starts if self.basis else exact
        for new, energy in zip(news.T, energies):
            self._add(new, rate, energy)

    def change_since(self, count: int, frequencies: list[float]) -> float:
        """The largest change of the strongest current at these angular frequencies since the space had `count` directions."""
        pattern = int(np.abs(self._linked).max(axis=0).argmax())
        basis = np.stack(self.basis, axis=1)
        ohm, henry = self._products(self._resistive), self._products(self._inductive)
        pushed, worst = sum(_rows(self.basis, rows).T @ self._linked[rows, pattern] for rows in self._portions()), 0.0
        for frequency in frequencies:
            now, former = (np.zeros(len(self.basis), complex) for _ in range(2))
            for answer, size in ((now, len(self.basis)), (former, count)):
                answer[:size] = np.linalg.solve((ohm + 1j * frequency * henry)[:size, :size], -1j * frequency * pushed[:size])
            sizes = [math.hypot(*(float(np.linalg.norm(self._eddies.currents(basis @ part))) for part in (mixture.real, mixture.imag)))
                     for mixture in (now - former, now)]
            worst = max(worst, sizes[0] / max(sizes[1], 1e-300))
        return worst

    def _predicted(self, rate: float, targets: np.ndarray) -> np.ndarray:
        if not self.basis:
            if self._known is None:
                return np.zeros(targets.shape)
            shapes = self._known.shapes
            return shapes @ (shapes.T @ targets / (1 + rate * self._known.seconds)[:, None])
        basis = np.stack(self.basis, axis=1)
        matrix = basis.T @ (np.stack(self._resistive, axis=1) + rate * np.stack(self._inductive, axis=1))
        return basis @ linalg.solve((matrix + matrix.T) / 2, basis.T @ targets, assume_a="pos")

    def _add(self, missing: np.ndarray, rate: float, energy: float) -> None:
        """Take a direction into the space, scaled to unit resistance, unless it is no more than rounding."""
        resistive, inductive = self._eddies.resistive(missing), self._eddies.inductive(missing)
        size = math.sqrt(max(missing @ resistive + rate * (missing @ inductive), 0.0))
        if size <= _NEW * energy:
            return
        for _ in range(2):
            for vector, push in zip(self.basis, self._resistive):
                missing = missing - (push @ missing) * vector
        resistive, inductive = self._eddies.resistive(missing), self._eddies.inductive(missing)
        length = math.sqrt(max(missing @ resistive, 1e-300))
        self.basis.append((missing / length).astype(np.float32))
        self._resistive.append((resistive / length).astype(np.float32))
        self._inductive.append((inductive / length).astype(np.float32))

    def response(self, error: float) -> Response:
        if not self.basis:
            count = self._linked.shape[1]
            return Response(np.zeros((self._eddies.unknowns, 0)), np.zeros(0), np.zeros((0, count)), 0.0, tuple(self.rates))
        ohm, henry = self._products(self._resistive), self._products(self._inductive)
        seconds, turn = linalg.eigh((henry + henry.T) / 2, (ohm + ohm.T) / 2)
        shapes, push = np.empty((self._eddies.unknowns, len(turn)), np.float32), np.zeros((len(turn), self._linked.shape[1]))
        for rows in self._portions():
            part = _rows(self.basis, rows) @ turn
            shapes[rows] = part
            push += part.T @ self._linked[rows]
        return Response(shapes, np.maximum(seconds, 1e-15), push, error, tuple(self.rates))

    def _products(self, images: list[np.ndarray]) -> np.ndarray:
        """Every direction times every image, in portions: all of them at once in full precision would fill the memory."""
        return sum(_rows(self.basis, rows).T @ _rows(images, rows) for rows in self._portions())

    def _portions(self) -> Iterator[slice]:
        return (slice(first, first + _ROWS) for first in range(0, self._eddies.unknowns, _ROWS))
