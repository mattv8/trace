"""What a calculation will need of the memory, from the sizes of its arrays. Nothing here looks at the memory in use, or the mesh
of a run would depend on chance."""

import ctypes
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import is_dataclass

import numpy as np
import shapely
from scipy import sparse
from scipy.sparse.csgraph import connected_components

from .conduction import twice_areas
from .currents import MOST_EDDY
from .mesh import MOST_CELLS, Mesh
from .raster import Grid
from .response import MOST_RATES
from .run import Run
from .solution import MOST_PATTERNS, Solution, can_have_eddies

Refine = Sequence[tuple[str | None, shapely.Geometry | None, float]]

_PER_CELL = 4  # Triangles of a square cell, with those that borders cut.
_LIBRARIES = 250 * 2**20  # The program with its libraries and the board.
_FOR_PARTS = 0.2  # Share of the memory for what works side by side.
_SINGLE, _DOUBLE = 4, 8  # Bytes of a number.
_GRID_BYTES, _PAIR_BYTES = 40, 24  # For every cell of a layer, copper or not, and for every pair of layers.
_FIRST_PATTERNS = 2  # Of current in a net, before any is known.
_ONE_PLANE = 8  # Numbers for every cell and pattern while one plane is drawn.
_SEARCHED = 8  # Vectors over all unknowns that a solution at one rate works with.
_M_ARENA_MAX = -8  # As malloc.h numbers it.
_COURSES, _PAD_COURSES = 7, 2  # Copies of all patterns and of the voltages at all pads, over all samples.
_ALLOCATOR = 1.15  # What the program holds against what its arrays need.


def share_heaps() -> None:
    """glibc gives threads heaps of their own, and each keeps what was freed in it. On eight threads that is some hundred megabytes
    more than the arrays need."""
    if mallopt := getattr(ctypes.CDLL(None), "mallopt", None):
        mallopt(_M_ARENA_MAX, 2)


def for_parts(memory_bytes: float) -> float:
    return _FOR_PARTS * memory_bytes


def for_pictures(run: Run, solution: Solution, memory_bytes: float) -> float:
    """What the pictures of a solution may hold beside it."""
    return memory_bytes / _ALLOCATOR - _LIBRARIES - for_parts(memory_bytes) - _for_samples(run, solution) - _held(solution)


def _for_samples(run: Run, solution: Solution) -> float:
    """The record, and what works on all of its samples: courses are copied to be reduced, and every pad gets its voltage."""
    pads = sum(len(net.pads) for net in run.board.nets.values())
    return _held([run.retained, run.record, run.amperes]) + (_COURSES * len(solution.course) + _PAD_COURSES * pads) * len(solution.axis) * solution.course.itemsize


def needed(run: Run, solution: Solution, pitch: float, divisions: int, refine: Refine, memory_bytes: float) -> float:
    """The most that a finer mesh will hold, from the solution on a coarser one. `refine` is that of `Copper` for the finer one."""
    currents, copper = solution.currents, solution.copper
    tracks = sum(_held(flow) * _more_triangles(net.net, flow.mesh, divisions / copper.divisions, refine) for net in currents.nets for flow in net.flow.meshes)
    poured = {net.net: net.columns.stop - net.columns.start for net in currents.nets}
    if currents.eddies:
        eddies = len(currents.eddy_course)
        more = currents.eddies.unknowns * (copper.grid.pitch / pitch) ** 2 - _plane_cells(run, copper.grid.pitch) * (copper.grid.pitch / pitch) ** 2
    else:
        eddies, more = min(currents.resistive, MOST_EDDY) if can_have_eddies(solution.analysis, solution.axis) else 0, 0.0
    return _whole(run, memory_bytes, _for_samples(run, solution) + tracks + _for_planes(run, pitch, poured, eddies, max(more, 0.0)))


def needed_first(run: Run, pitch: float, memory_bytes: float) -> float:
    """About what the first mesh will hold, from the board alone, without its tracks."""
    eddies = min(_FIRST_PATTERNS * len(run.amperes), MOST_EDDY) if can_have_eddies(run.record.analysis, run.record.x) else 0
    return _whole(run, memory_bytes, _held([run.retained, run.record, run.amperes]) + _for_planes(run, pitch, dict.fromkeys(run.amperes, _FIRST_PATTERNS), eddies, 0.0))


def estimate_scoped_second_mesh(full_record, run: Run, solution: Solution, second_pitch: float, second_divisions: int,
                                refine: Refine, room_bytes: float) -> float:
    """Estimate a scoped mesh while retaining the original recording."""
    nets = [net for net in solution.currents.nets if net.net in run.board.nets]
    copper, currents = solution.copper, solution.currents
    scale = second_divisions / copper.divisions
    tracks = sum(_held(flow) * _more_triangles(net.net, flow.mesh, scale, refine) for net in nets for flow in net.flow.meshes)
    poured = {net.net: net.columns.stop - net.columns.start for net in nets}
    if currents.eddies:
        eddies = len(currents.eddy_course)
        more = (currents.eddies.unknowns - _plane_cells(run, copper.grid.pitch)) * (copper.grid.pitch / second_pitch) ** 2
    else:
        eddies = min(currents.resistive, MOST_EDDY) if can_have_eddies(solution.analysis, solution.axis) else 0
        more = 0.0
    patterns = max(sum(poured.values()), 2 * len(run.board.nets)) + eddies * MOST_RATES
    pads = sum(len(net.pads) for net in run.board.nets.values())
    samples = (_held([run.retained, run.record, run.amperes])
               + (_COURSES * patterns + _PAD_COURSES * pads) * len(run.record.x) * solution.course.itemsize)
    return float(_whole(run, room_bytes, samples + tracks + _for_planes(run, second_pitch, poured, eddies, max(more, 0.0))))


def _whole(run: Run, memory_bytes: float, arrays: float) -> float:
    return _ALLOCATOR * (_LIBRARIES + for_parts(memory_bytes) + arrays)


def _plane_cells(run: Run, pitch: float) -> float:
    return sum(area.area for net in run.board.nets.values() for area in net.fills.values()) / pitch**2


def _for_planes(run: Run, pitch: float, patterns: Mapping[str, int], eddies: int, more_unknowns: float) -> float:
    """What planes hold on a grid of this pitch: the solution, and beside it either the search for eddies or the pictures. It counts
    every pour, because one that was too narrow for a coarser grid can become a plane. `patterns` counts those of each net."""
    nets, grid = run.board.nets.values(), Grid.around(run.board.bounds, pitch)
    layers = len({layer for net in nets for layer in net.fills})
    solved = drawn = 0.0
    for net in nets:
        cells, count = sum(area.area for area in net.fills.values()) / pitch**2, patterns.get(net.name, 0)
        solved += cells * _DOUBLE * (count + 2)  # Volts, and the two numbers of every cell.
        drawn += cells * _DOUBLE * (2 * count + 3)  # Voltages along the net are put together from copies.
    shown = min(sum(patterns.values()) + eddies * MOST_RATES, MOST_PATTERNS)
    drawn += grid.cells * shown * _SINGLE * (2 * layers + _ONE_PLANE)
    unknowns = (_plane_cells(run, pitch) + more_unknowns) * eddies * MOST_RATES * _SINGLE
    searched = (_plane_cells(run, pitch) + more_unknowns) * eddies * (2 * _SINGLE * MOST_RATES + _SEARCHED * _DOUBLE)
    return grid.cells * layers * (_GRID_BYTES + _PAIR_BYTES * layers) + solved + unknowns + max(searched, drawn)


def _more_triangles(net: str, mesh: Mesh, divisions: float, refine: Refine) -> float:
    """How many times as many triangles a mesh of the same copper will have at most."""
    asked, first = [(area, size) for name, area, size in refine if name in (None, net)], mesh.first_strip_triangle
    if not asked or not first:
        return max(1.0, divisions)
    triangles = mesh.triangles[:first]
    links = sparse.coo_array((np.ones(2 * first, np.int8), (np.tile(triangles[:, 0], 2), triangles[:, 1:].T.ravel())), shape=(len(mesh.points),) * 2)
    patch = connected_components(links, directed=False)[1][triangles[:, 0]]
    patch = np.unique(patch, return_inverse=True)[1]
    corners, count = mesh.points[triangles], int(patch.max()) + 1
    areas = np.bincount(patch, twice_areas(corners) / 2)
    low, high = np.full((count, 2), np.inf), np.full((count, 2), -np.inf)
    np.minimum.at(low, patch, corners.min(axis=1))
    np.maximum.at(high, patch, corners.max(axis=1))
    around, size = shapely.box(*low.T, *high.T), np.full(count, np.inf)
    for area, cell in asked:
        touched = np.ones(count, bool) if area is None else shapely.intersects(around, area)
        size[touched] = np.minimum(size[touched], cell)
    cells = np.minimum(areas / size**2, MOST_CELLS)
    return max(1.0, divisions) + _PER_CELL * float(cells.sum()) / len(mesh.triangles)


def _held(item: object) -> float:
    """Bytes of all arrays in it."""
    return sum(array.nbytes for array in {id(array): array for array in _arrays(item)}.values())


def _arrays(item: object) -> Iterator[np.ndarray]:
    if isinstance(item, np.ndarray):
        yield item if item.base is None or not isinstance(item.base, np.ndarray) else item.base
    elif isinstance(item, sparse.csr_array):
        yield from (item.data, item.indices, item.indptr)
    elif isinstance(item, Mapping):
        for value in item.values():
            yield from _arrays(value)
    elif isinstance(item, (list, tuple)):
        for value in item:
            yield from _arrays(value)
    elif type(item).__module__.startswith(__package__) or is_dataclass(item):
        yield from _arrays(vars(item))  # With what it has calculated and kept.
