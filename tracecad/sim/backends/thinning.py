"""Leave out the samples of a long run that a straight line between their neighbours replaces."""

import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

import numpy as np

from .recording import Plot, refuse_no_number

ALWAYS_KEPT = 100_000  # A run of so many samples stays as it is.
LEAST_SHARE, MOST_SHARE = 0.0005, 0.01  # Of the largest value of a quantity.
_FINER = 1.1  # How much larger each share is than the one tried below it.
ROUNDING = 1e-6  # No ampere or volt below this counts.
_FIRST_LOOK = 8


class TooManySamples(ValueError):
    def __init__(self) -> None:
        super().__init__("This run has too many samples for the fields. Record a shorter part of it.")


@dataclass(frozen=True)
class Loss:
    """How far the samples of a plot may be from those of the run: by a share of the largest value of their quantity, or by
    `rounding` in amperes or volts, whichever is more."""

    share: float = 0.0
    rounding: float = 0.0

    def tolerance(self, peaks: np.ndarray) -> np.ndarray:
        return np.maximum(self.share * peaks, self.rounding)


def thin(plot: Path, target: Path, most_rows: int, before: Loss = Loss()) -> float:
    """Write the plot with at most so many rows to `target`, and return the share of each quantity that was given up for it.

    Up to 100,000 rows it is a copy, and the share 0. TooManySamples if 1 % is not enough. `before` is what the plot lost
    when it was thinned already. The share contains it, and never passes 1 % either.
    """
    whole = Plot.open(plot)
    if whole.rows <= ALWAYS_KEPT:
        shutil.copyfile(plot, target)
        return before.share
    marks = Landmarks.of(whole)
    share, kept = _least_share(whole, marks, most_rows, before)
    with target.open("wb") as handle:
        handle.write(whole.header_for(len(kept)))
        for first, table in _numbered(whole, overlap=0):
            handle.write(table[_within(kept, first, len(table))].tobytes())
    return share


@dataclass(frozen=True)
class Landmarks:
    """The rows that stay whatever the share: both ends, and the extremes and the steepest change of each quantity.

    The first row counts for neither. A run from declared voltages holds them there with currents that no part draws,
    and takes the second row in its place.
    """

    rows: np.ndarray
    peaks: np.ndarray

    @classmethod
    def of(cls, plot: Plot) -> "Landmarks":
        count = len(plot.names) - 1
        least, most, steepest = (_Largest(count) for _ in range(3))
        for first, table in _numbered(plot, overlap=1):
            refuse_no_number(table[:, 0], table[:, 1:])
            steps = np.diff(table[:, 0])
            if plot.kind.kind == "c" or not np.all(steps > 0):
                raise ValueError("Only a run over time can lose samples, and its axis has to grow.")
            skipped = first == 0
            values = table[skipped:, 1:]
            most.see(values, first + skipped)
            least.see(-values, first + skipped)
            if len(values) > 1:
                steepest.see(np.abs(np.diff(values, axis=0)) / steps[skipped:, None], first + skipped)
        rows = np.concatenate([[0, 1, plot.rows - 1], least.rows, most.rows, steepest.rows, steepest.rows + 1])
        return cls(np.unique(rows), np.maximum(np.abs(least.values), np.abs(most.values)))


class _Largest:
    """The largest value of each column so far, and the first row that has it."""

    def __init__(self, columns: int):
        self.values = np.full(columns, -np.inf)
        self.rows = np.zeros(columns, dtype=np.int64)

    def see(self, table: np.ndarray, first: int) -> None:
        rows = np.argmax(table, axis=0)
        values = table[rows, np.arange(table.shape[1])]
        larger = values > self.values
        self.values[larger], self.rows[larger] = values[larger], rows[larger] + first


def _least_share(plot: Plot, marks: Landmarks, most_rows: int, before: Loss) -> tuple[float, np.ndarray]:
    """The smallest share with which the rest fits, and the rows that stay."""
    least = before.share + LEAST_SHARE
    if least > MOST_SHARE:
        raise TooManySamples

    def kept_with(share: float) -> np.ndarray | None:
        after = Loss(share, before.rounding + ROUNDING)
        return _kept(plot, marks, after.tolerance(marks.peaks) - before.tolerance(marks.peaks), most_rows)

    steps = np.ceil(np.log(MOST_SHARE / least) / np.log(_FINER))
    shares = np.geomspace(least, MOST_SHARE, int(steps) + 1).tolist()
    kept = kept_with(shares[0])
    if kept is not None:
        return shares[0], kept
    too_small, enough = 0, len(shares) - 1
    if (kept := kept_with(shares[-1])) is None:
        raise TooManySamples
    while enough - too_small > 1:
        middle = (too_small + enough) // 2
        if (fewer := kept_with(shares[middle])) is None:
            too_small = middle
        else:
            enough, kept = middle, fewer
    return shares[enough], kept


def _kept(plot: Plot, marks: Landmarks, tolerance: np.ndarray, most_rows: int) -> np.ndarray | None:
    """The rows that stay if each quantity may miss by its tolerance, or None if they are too many."""
    found, count = [np.zeros(1, dtype=np.int64)], 1
    for first, table in _numbered(plot, overlap=1):
        rows = _bends(table, tolerance, _within(marks.rows, first, len(table)))
        found.append(rows + first)
        count += len(rows)
        if count > most_rows:
            return None
    return np.concatenate(found)


def _bends(table: np.ndarray, tolerance: np.ndarray, marks: np.ndarray) -> np.ndarray:
    """The rows after the first one at which straight lines have to bend to pass every quantity within its tolerance.

    From each bend, the slopes that pass all samples so far form a cone. The line may end at any sample inside it.
    """
    x, values = table[:, 0], table[:, 1:]
    moving = np.ptp(values, axis=0) > tolerance  # Any line between two samples of the others is good enough.
    scaled = values[:, moving] / tolerance[moving]
    found = []
    for start, stop in pairwise(np.unique(np.concatenate([[0], marks, [len(table) - 1]])).tolist()):
        while start < stop:
            start = _farthest(x, scaled, start, stop)
            found.append(start)
    return np.array(found, dtype=np.int64)


def _farthest(x: np.ndarray, scaled: np.ndarray, start: int, stop: int) -> int:
    """The last row up to `stop` to which one line from `start` passes all samples between."""
    lowest, highest = np.full((1, scaled.shape[1]), -np.inf), np.full((1, scaled.shape[1]), np.inf)
    farthest, first, look = start + 1, start + 1, _FIRST_LOOK
    while first <= stop:
        last = min(first + look, stop + 1)
        run = 1 / (x[first:last, None] - x[start])
        slopes = (scaled[first:last] - scaled[start]) * run
        lows = np.maximum.accumulate(np.concatenate([lowest, slopes - run]))
        highs = np.minimum.accumulate(np.concatenate([highest, slopes + run]))
        fits = ((slopes >= lows[:-1]) & (slopes <= highs[:-1])).all(axis=1)
        if fits.any():
            farthest = first + int(np.flatnonzero(fits)[-1])
        if (lows[-1] > highs[-1]).any():
            break
        lowest, highest, first, look = lows[-1:], highs[-1:], last, 2 * look
    return farthest


def _numbered(plot: Plot, overlap: int) -> Iterator[tuple[int, np.ndarray]]:
    """The tables of the plot, each with the number of its first row."""
    first = 0
    for table in plot.tables(overlap):
        yield first, table
        first += len(table) - overlap


def _within(rows: np.ndarray, first: int, count: int) -> np.ndarray:
    """Those of the rows that lie in a table, counted from its first one."""
    start, stop = np.searchsorted(rows, [first, first + count])
    return rows[start:stop] - first
