"""Pictures of the magnetic and electric field at heights beside the board.

A picture has far fewer squares than the field has detail. Each square therefore holds the field at the one point in it where
the run is strongest, so that no track disappears between two points and patterns still add up.
"""

import math
from collections.abc import Callable, Sequence
from itertools import chain

import numpy as np
from scipy.spatial import cKDTree

from .crew import side_by_side
from .electric import Potentials
from .magnetic import STEP_SHARE, by_depth, depth_of, level_bytes, levels
from .solution import Peak, Solution
from .sources import Moments, Upright

Bounds = tuple[float, float, float, float]
_FINEST_SHARE = 0.4  # Least side of a square against its height.
_FINEST_MM = 0.2
_WORST_STEP_SHARE = 2 * STEP_SHARE  # Distance of the points against the height where the memory is short.
_BYTES = 6  # Of one vector.
_ABOVE_COPPER_MM = 0.25  # Distance of the points above tracks where the highest value is looked for.
PART_REACH_MM = 2.0


def pairs(heights: Sequence[float]) -> list[tuple[float, ...]]:
    """Heights above and below the board that share a grid, the nearest first."""
    return [tuple(height for height in heights if abs(height) == size) for size in sorted({abs(height) for height in heights})]


def square_sizes(bounds: Bounds, groups: Sequence[tuple[float, ...]], patterns: int, most_bytes: float) -> list[float]:
    """Squares in proportion to the height, as fine as the bytes allow."""
    left, top, right, bottom = bounds
    area = (right - left) * (bottom - top)
    needed = sum(len(group) * area * patterns * _BYTES / group[0] ** 2 for group in groups)
    share = max(math.sqrt(needed / max(most_bytes, 1)), _FINEST_SHARE)
    return [max(share * abs(group[0]), _FINEST_MM) for group in groups]


def strongest(field: np.ndarray, every: int, size: Callable[[np.ndarray], np.ndarray]) -> np.ndarray:
    """The field [pattern, i, j, component] at the strongest of the `every` x `every` points of each square.

    `size` tells the largest length over the run of vectors [place, component, pattern].
    """
    patterns, nx, ny, components = field.shape
    across, down = -(-nx // every), -(-ny // every)
    lengths = np.full((across * every, down * every), -1.0)
    lengths[:nx, :ny] = size(np.moveaxis(field, 0, -1).reshape(-1, components, patterns)).reshape(nx, ny)
    best = lengths.reshape(across, every, down, every).transpose(0, 2, 1, 3).reshape(across, down, -1).argmax(axis=-1)
    i = np.arange(across)[:, None] * every + best // every
    j = np.arange(down)[None, :] * every + best % every
    return field[:, i, j]


def magnetic_levels(solution: Solution, bounds: Bounds, thickness: float, heights: Sequence[float],
                    most_bytes: float, spare_bytes: float) -> tuple[list[dict], tuple[str, Peak, float] | None, bool]:
    """One entry per distance from the board, with the highest value above copper away from parts. The second result is that
    value at the lowest height above the board, with the net it belongs to, and that height.

    `most_bytes` belong to the file. If both sides of the board do not fit into `spare_bytes` of memory, one comes after the other. If one alone does
    not, its points lie further apart, and the third result says so."""
    mixing = solution.reduced.mixing
    if not mixing.shape[1]:
        return [], None, False
    pieces, uprights = solution.currents.sources(mixing)
    pieces = by_depth(pieces)
    owners, places = _above_copper(solution)
    entries, ranked, is_coarse = [], None, False
    groups = pairs(heights)
    for group, wanted in zip(groups, square_sizes(bounds, groups, mixing.shape[1], most_bytes)):
        every = math.ceil(wanted / (STEP_SHARE * abs(group[0])))
        usual, least = every, math.ceil(wanted / (_WORST_STEP_SHARE * abs(group[0])))
        while every > least and level_bytes(bounds, wanted / every, 1, pieces, uprights)[0] > spare_bytes:
            every -= 1
        is_coarse |= every < usual
        step = wanted / every
        slices, highest = [], []
        is_tight = level_bytes(bounds, step, len(group), pieces, uprights)[0] > spare_bytes
        depths = [depth_of(height, thickness) for height in group]
        at_once = [[depth] for depth in depths] if is_tight else [depths]
        for height, level in zip(group, chain.from_iterable(levels(bounds, step, some, pieces, uprights) for some in at_once)):
            slices.append(strongest(level.everywhere(), every, lambda vectors: solution.peaks(vectors, coarse=True)[0]))
            size, sample = solution.peaks(np.moveaxis(level.at(places), 0, -1))
            best = int(size.argmax())
            highest.append(float(size[best]))
            if ranked is None and height > 0:
                ranked = owners[best], Peak(float(size[best]), tuple(places[best]), int(sample[best])), height
        entries.append(_entry(level.nodes.grid.origin, every * step, group, np.stack(slices, axis=1), highest))
    return entries, ranked, is_coarse


def electric_levels(solution: Solution, potentials: Potentials, course: np.ndarray, origin: tuple[float, float], pitch: float,
                    bounds: Bounds, heights: Sequence[float], most_bytes: float) -> list[dict]:
    """One entry per distance from the board from charges on cells of `pitch` mm. `course` belongs to the voltage patterns."""
    groups = pairs(heights)

    def at(group: tuple[float, ...], wanted: float) -> dict:
        every = math.ceil(wanted / pitch - 1e-6)
        slices = [strongest(potentials.at_height(height), every, lambda vectors: solution.lengths(vectors, course)) for height in group]
        return _entry(origin, every * pitch, group, np.stack(slices, axis=1), None)

    return list(side_by_side(lambda task: at(*task), zip(groups, square_sizes(bounds, groups, len(course), most_bytes)), potentials.level_bytes))


def electric_surface(solution: Solution, potentials: Potentials, course: np.ndarray, origin: tuple[float, float], pitch: float,
                     most_bytes: float) -> dict:
    """The field along the board beside its upper copper, in squares of 0.2 mm or the finest that the bytes allow."""
    field = potentials.along_the_surface()
    points = field.shape[1] * field.shape[2]
    every = max(round(_FINEST_MM / pitch), math.ceil(math.sqrt(points * len(course) * _BYTES / max(most_bytes, 1))), 1)
    return _entry(origin, every * pitch, (0.0,), strongest(field, every, lambda vectors: solution.lengths(vectors, course))[:, None], None)


def _entry(origin: tuple[float, float], pitch: float, heights: tuple[float, ...], values: np.ndarray, highest: list[float] | None) -> dict:
    entry = {"origin_mm": list(origin), "pitch_mm": pitch, "size": list(values.shape[2:4]), "heights_mm": list(heights), "values": values}
    return entry if highest is None else {**entry, "highest": highest}


def _above_copper(solution: Solution) -> tuple[list[str], np.ndarray]:
    """Points above all copper off the grid that carries current, and their nets. Those near a part only count alone."""
    owners, points = [], []
    for net in solution.currents.nets:
        for flow in net.flow.meshes:
            mesh = flow.mesh
            for strip in mesh.strips:
                count = max(2, math.ceil(strip.length / _ABOVE_COPPER_MM) + 1)
                points.append(strip.start + np.linspace(0, 1, count)[:, None] * (strip.end - strip.start))
                owners += [net.net] * count
            patches = mesh.points[mesh.triangles[:mesh.first_strip_triangle]].mean(axis=1)
            kept = patches[np.unique(np.floor(patches / _ABOVE_COPPER_MM), axis=0, return_index=True)[1]] if len(patches) else patches
            points.append(kept)
            owners += [net.net] * len(kept)
    places = np.concatenate(points) if points else np.empty((0, 2))
    if not len(places):
        names = [net.net for net in solution.currents.nets for _ in net.drive.pins]
        return names, np.array([solution.copper.board.nets[net.net].pads[pin].at for net in solution.currents.nets for pin in net.drive.pins])
    away = ~_beside_parts(solution.currents.parts, solution.currents.leads, places)
    if away.any():
        places, owners = places[away], [owner for owner, stays in zip(owners, away) if stays]
    return owners, places


def _beside_parts(parts: Sequence[Moments], leads: Upright, places: np.ndarray) -> np.ndarray:
    """Whether the assumed path of the current inside a part decides the field at a place."""
    paths = cKDTree(np.concatenate([*(part.at for part in parts), leads.at]))
    return paths.query(places)[0] <= PART_REACH_MM
