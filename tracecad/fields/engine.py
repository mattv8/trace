"""From a recorded run and a filled board to the data set, on the coarsest mesh that a finer one confirms."""

import math
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path

import numpy as np

from . import memory
from .board import Board, layers_of
from .conduction import Copper
from .crew import crew
from .dataset import FieldSet
from .options import Options, Room, stack_of
from .picture import MOST_BYTES, Picture, expected_seconds
from .recovery import (
    ScopeInfo,
    refinements_for,
    schedule_for,
    scoped_inputs,
    scoped_placed,
)
from .response import MOST_RATES
from .run import Run
from .solution import Solution

Progress = Callable[[str, float], None]


_AGREE = 0.05
_LEAST_ERROR = 0.02  # Single values move by this much between any two meshes, however fine.
_SAFETY = 2.0  # A still finer mesh can change values a little more than the last step did.
_SLOWER = 1.9  # Time of a finer mesh against the number of its cells, at most as measured.
_SLOWER_WITH_MORE_RATES = 3.5  # The same if the coarser one needed fewer rates than there are: the finer one can need them all.
_DRAWING = 3.0  # Time that all copper takes to be drawn against that of the first mesh, at most as measured.
_FOR_MESHES = 0.6  # Share of the progress.
_SOLVED = 0.9  # Share of a mesh when its currents are known.
_COUNTS = 0.1  # Share of a kind's largest value from which two meshes have to agree on it.


def calculate(design: dict, path: Path, record, placed: Sequence, options: Options, progress: Progress, room: Room) -> FieldSet:
    memory.share_heaps()
    bar = _Bar(progress)
    with crew(room.threads, memory.for_parts(room.memory_bytes)):
        bar("Reading the board", 0.0)
        names, thickness = layers_of(path)
        stack, assumed = stack_of(design, options, names, thickness)
        board = Board.read(design, path, stack)
        full_board, full_record, full_placed = board, record, tuple(placed)
        board, record = scoped_inputs(board, record, options)
        if options.nets is not None:
            placed = scoped_placed(placed, board)
        run = replace(Run.of(design, board, record, placed), retained=full_record if full_record is not record else None)
        refinement = _Refinement(run, options, room, lambda text, share: bar(text, 0.05 + _FOR_MESHES * share))
        refinement.go_on()
        while True:
            begun = time.monotonic()
            spare = memory.for_pictures(refinement.run, refinement.solution, room.memory_bytes), memory.for_parts(room.memory_bytes)
            baseline_bytes = max(1.0, memory.needed_first(refinement.run, refinement.facts["pitch_mm"], room.memory_bytes))
            scope = ScopeInfo(design, full_board, full_record, full_placed, refinement._spent, baseline_bytes)
            found = Picture(refinement.run, refinement.solution, refinement.facts, refinement.unsure, options, assumed, spare,
                              lambda text, share: bar(text, 0.05 + _FOR_MESHES + (0.95 - _FOR_MESHES) * share),
                              scope_info=scope, room_bytes=room.memory_bytes).field_set(MOST_BYTES)
            refinement.pictures_s = time.monotonic() - begun
            # Somebody may have allowed more time while the pictures were made.
            if refinement.limited != "time" or refinement.hindrance():
                bar("Done", 1.0)
                return found
            bar.begin_anew()
            refinement.go_on()


class _Bar:
    """Progress that never falls. What begins anew shares what is left."""

    def __init__(self, report: Progress):
        self._report, self._from, self._reached = report, 0.0, 0.0

    def __call__(self, text: str, share: float) -> None:
        self._reached = max(self._reached, self._from + (1 - self._from) * share)
        self._report(text, self._reached)

    def begin_anew(self) -> None:
        self._from = self._reached


class _Refinement:
    """Ever finer meshes until two agree on every ranked value, there is no finer one, or time or memory ends it.

    `solution` is that of the finest mesh so far, `unsure` names the values that only one of the last two has, and `pictures_s` is
    how long everything after the meshes will take.
    """

    def __init__(self, run: Run, options: Options, room: Room, progress: Progress):
        self.run, self.solution, self.unsure, self.limited, self.pictures_s = run, None, [], "", 0.0
        self._options, self._room, self._progress = options, room, progress
        self._refine = refinements_for(run.board, options)
        self._levels, self._plain = schedule_for(run, options, self._refine, room.memory_bytes)
        self._done, self._spent, self._error, self._values = 0, 0.0, math.inf, {}

    def go_on(self) -> None:
        while self._done < len(self._levels):
            if self.solution is not None and (hindrance := self.hindrance()):
                self.limited = hindrance
                return
            self._solve(*self._levels[self._done])
            if self._agrees and self._options.mesh_mm is None:
                self.limited = "agreement"
                return
        self.limited = "request" if self._options.mesh_mm else "finest"

    def hindrance(self) -> str:
        """What keeps the next mesh from beginning, or nothing."""
        pitch, divisions = self._levels[self._done]
        if memory.needed(self.run, self.solution, pitch, divisions, self._refine, self._room.memory_bytes) > self._room.memory_bytes:
            return "memory"
        response = self.solution.currents.response
        slower = _SLOWER_WITH_MORE_RATES if response is None or len(response.rates) < MOST_RATES else _SLOWER
        expected = slower * (self.solution.copper.grid.pitch / pitch) ** 2 * self._spent
        return "time" if expected + self.pictures_s > self._room.seconds_left() else ""

    @property
    def _agrees(self) -> bool:
        return self._error <= _AGREE and not self.unsure

    def _solve(self, pitch: float, divisions: int) -> None:
        begun, run, is_plain = time.monotonic(), self.run, self._done < self._plain
        self.solution = None  # Both at once would not fit the memory.

        def report(text: str, share: float) -> None:
            self._progress(text, (self._done + share) / len(self._levels))

        self.solution = Solution.of(Copper(run.board, pitch, divisions, () if is_plain else self._refine), run.record.analysis, run.record.x, run.amperes, run.joined, report)
        report("Highest values", _SOLVED)
        before, self._values = self._values, _values(self.solution)
        self._spent = time.monotonic() - begun
        if self._done > self._plain:
            difference, self.unsure = _compared(before, self._values)
            self._error = max(_SAFETY * difference, _LEAST_ERROR)
        elif not self._done:
            self.pictures_s = _DRAWING * self._spent + expected_seconds(self.solution, self._options, self._room.threads)
        self._done += 1

    @property
    def facts(self) -> dict:
        copper = self.solution.copper
        return {"pitch_mm": copper.grid.pitch, "cells_across_track": copper.divisions,
                "triangles": sum(len(flow.mesh.triangles) for net in self.solution.currents.nets for flow in net.flow.meshes),
                "plane_cells": int(sum((sheet.label > 0).sum() for sheet in copper.sheets.values())),
                "error_pct": round(100 * self._error, 2) if math.isfinite(self._error) else None, "limited_by": self.limited,
                "automatic": self._options.mesh_mm is None}


def _values(solution: Solution) -> dict[tuple[str, str], float]:
    """What the places rank, as far as the mesh decides it."""
    values = {("density", net): peak.value for net, peak in solution.densities.items()}
    values |= {("loss", net): float(loss[solution.covered].max(initial=0.0)) for net, loss in solution.losses.items()}
    for net, path in solution.returns.items():
        values["detour", net] = path.fast
    for net in solution.currents.nets:
        volts = np.stack(list(net.flow.pad_volts.values())) @ solution.course[net.columns][:, solution.covered]
        values["drop", net.net] = float(np.abs(volts - volts[0]).max())
    return values


def _compared(one: Mapping, other: Mapping) -> tuple[float, list[tuple[str, str]]]:
    """The largest relative difference of the values that both have, and the values that only one has. Those that are small in both do
    not count."""
    largest: dict[str, float] = {}
    for (kind, _), value in (*one.items(), *other.items()):
        largest[kind] = max(largest.get(kind, 0.0), value)

    def counts(values: Mapping, key: tuple[str, str]) -> bool:
        return values.get(key, 0.0) > _COUNTS * largest[key[0]]

    ranked = [key for key in one.keys() | other.keys() if counts(one, key) or counts(other, key)]
    shared = [abs(one[key] - other[key]) / (other if counts(other, key) else one)[key] for key in ranked if key in one and key in other]
    return max(shared, default=0.0), sorted(key for key in ranked if key not in one or key not in other)
