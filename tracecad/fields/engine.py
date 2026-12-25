"""From a recorded run and a filled board to the data set, on the coarsest mesh that a finer one confirms."""

import math
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import numpy as np
import shapely

from . import kernels
from .board import Board, layers_of
from .conduction import Copper
from .crew import crew
from .dataset import FieldSet
from .options import Options, stack_of
from .picture import MOST_BYTES, Picture
from .raster import Grid
from .run import Run
from .solution import Solution

Progress = Callable[[str, float], None]


_AGREE = 0.05
_LEAST_ERROR = 0.02  # Single values move by this much between any two meshes, however fine.
_SAFETY = 2.0  # A still finer mesh can change values a little more than the last step did.
_LEVELS = {"standard": ((0.4, 2), (0.2, 3), (0.1, 4)), "fine": ((0.4, 2), (0.2, 3), (0.1, 4), (0.05, 6))}
_LARGE_MM2, _LARGE_LEVELS = 3000.0, ((1.6, 1), (0.8, 2))  # Boards from this area on begin with coarser meshes.
_MOST_CELLS = 300_000  # On all planes together: stays below 1.2 GB.
_GROWTH = 2.8  # Time of the second mesh against that of the first, as measured.
_STEEPER = 1.3  # The same ratio at the next step against that of the last one, at most as measured.
_FOR_MESHES = 0.6  # Share of the time in which a finer mesh has to be expected to end.
_COUNTS = 0.1  # Share of a kind's largest value from which two meshes have to agree on it.


def calculate(design: dict, path: Path, record, placed: Sequence, options: Options, progress: Progress) -> FieldSet:
    with crew(kernels.THREADS):
        return _calculated(design, path, record, placed, options, progress)


def _calculated(design: dict, path: Path, record, placed: Sequence, options: Options, progress: Progress) -> FieldSet:
    started = time.monotonic()
    progress("Reading the board", 0.0)
    names, thickness = layers_of(path)
    stack, assumed = stack_of(design, options, names, thickness)
    board = Board.read(design, path, stack)
    run = Run.of(design, board, record, placed)
    solution, mesh, unsure = _refined(board, run, options, started, lambda text, share: progress(text, 0.05 + 0.6 * share))
    return Picture(run, solution, mesh, unsure, options, assumed, lambda text, share: progress(text, 0.65 + 0.35 * share)).field_set(MOST_BYTES)


def _refined(board: Board, run: Run, options: Options, started: float, progress: Progress) -> tuple[Solution, dict, list[tuple[str, str]]]:
    """Ever finer meshes until two agree on every ranked value, or time or memory ends it. Last are the values that only one of the
    last two has."""
    levels = _levels(options)
    left, top, right, bottom = board.bounds
    if options.mesh_mm is None and (right - left) * (bottom - top) > _LARGE_MM2:
        levels = [*_LARGE_LEVELS, *levels]
    refine = _refinements(board, options)
    before, solution, spent, growth, error, unsure, limited = None, None, 0.0, _GROWTH, math.inf, [], "agreement"
    for index, (pitch, divisions) in enumerate(levels):
        remaining = options.seconds * _FOR_MESHES - (time.monotonic() - started)
        cells = Grid.around(board.bounds, pitch).cells * len({layer for net in board.nets.values() for layer in net.fills})
        if before is not None and options.mesh_mm is None and (cells > _MOST_CELLS or growth * spent > remaining):
            limited = "memory" if cells > _MOST_CELLS else "time"
            break
        begun = time.monotonic()
        solution = None  # Both at once would not fit the memory.
        solution = Solution.of(Copper(board, pitch, divisions, refine), run.record.analysis, run.record.x, run.amperes, run.joined,
                               lambda text, share, index=index: progress(text, (index + share) / len(levels)))
        values = _values(solution)
        taken = time.monotonic() - begun
        growth, spent = max(_GROWTH, _STEEPER * taken / spent) if spent else _GROWTH, taken
        if before is not None:
            difference, unsure = _compared(before, values)
            error = max(_SAFETY * difference, _LEAST_ERROR)
            if error <= _AGREE and not unsure and options.mesh_mm is None:
                break
        before = values
    else:
        limited = "request" if options.mesh_mm else "agreement" if error <= _AGREE and not unsure else "finest"
    elements = sum(len(flow.mesh.triangles) for net in solution.currents.nets for flow in net.flow.meshes)
    return solution, {"pitch_mm": solution.copper.grid.pitch, "cells_across_track": solution.copper.divisions, "triangles": elements,
                      "plane_cells": int(sum((copper.label > 0).sum() for copper in solution.copper.sheets.values())),
                      "error_pct": round(100 * error, 2) if math.isfinite(error) else None, "limited_by": limited,
                      "automatic": options.mesh_mm is None}, unsure


def _levels(options: Options) -> list[tuple[float, int]]:
    if options.mesh_mm is None:
        return list(_LEVELS[options.detail])
    return [(2 * options.mesh_mm, 2), (options.mesh_mm, 4)]


def _refinements(board: Board, options: Options) -> list[tuple[str | None, shapely.Geometry | None, float]]:
    found = [(None, None, options.mesh_mm)] if options.mesh_mm else []
    for item in options.refine:
        if item.net is not None:
            if item.net not in board.nets:
                raise ValueError(f"refine names {item.net}, which has no copper that can be calculated")
            found.append((item.net, None, item.mesh_mm))
        elif item.ref is not None:
            pads = [pad.shape for net in board.nets.values() for pin, pad in net.pads.items() if pin[0] == item.ref]
            if not pads:
                raise ValueError(f"refine names {item.ref}, which is not on the board")
            found.append((None, shapely.box(*shapely.union_all(pads).bounds).buffer(1.0), item.mesh_mm))
        else:
            found.append((None, shapely.box(*item.box_mm), item.mesh_mm))
    return found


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
    """The largest relative difference of the values that both have, and the values that only one has. Small ones do not count."""
    largest: dict[str, float] = {}
    for (kind, _), value in (*one.items(), *other.items()):
        largest[kind] = max(largest.get(kind, 0.0), value)

    def counts(values: Mapping, key: tuple[str, str]) -> bool:
        return values.get(key, 0.0) > _COUNTS * largest[key[0]]

    shared = [abs(one[key] - value) / value for key, value in other.items() if key in one and counts(other, key)]
    return max(shared, default=0.0), sorted(key for key in one.keys() ^ other.keys() if counts(one, key) or counts(other, key))
