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
from .response import MOST_RATES
from .run import Run
from .solution import Solution

Refine = Sequence[tuple[str | None, shapely.Geometry | None, float]]

_PER_CELL = 4  # Triangles of a square cell, with those that borders cut.
_LIBRARIES = 250 * 2**20  # The program with its libraries and the board.
_FOR_PARTS = 0.2  # Share of the memory for what works side by side.
_SINGLE, _DOUBLE = 4, 8  # Bytes of a number.
_GRID_BYTES, _PAIR_BYTES = 40, 24  # For every cell of a layer, copper or not, and for every pair of layers.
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
    return _held([run.record, run.amperes]) + (_COURSES * len(solution.course) + _PAD_COURSES * pads) * len(solution.axis) * solution.course.itemsize


def needed(run: Run, solution: Solution, pitch: float, divisions: int, refine: Refine, memory_bytes: float) -> float:
    """The most that a finer mesh will hold, from the solution on a coarser one. `refine` is that of `Copper` for the finer one."""
    currents, copper = solution.currents, solution.copper
    finer = (copper.grid.pitch / pitch) ** 2
    poured = [(net.name, layer, area.area) for net in run.board.nets.values() for layer, area in net.fills.items()]
    # A pour that was too narrow for the coarser grid can become a plane on the finer one.
    new_cells = max(0.0, sum(area for *_, area in poured) - sum(area.area for area in copper.planes.values())) / pitch**2
    layers = len({layer for _, layer, _ in poured})
    on_grid = copper.grid.cells * finer * layers * (_GRID_BYTES + _PAIR_BYTES * layers) + new_cells * _DOUBLE * currents.resistive
    flows = sum(sum(_held(flow) * _more_triangles(net.net, flow.mesh, divisions / copper.divisions, refine) for flow in net.flow.meshes) + _held(net.flow.planes) * finer for net in currents.nets)
    unknowns, patterns = new_cells, min(currents.resistive, MOST_EDDY) if solution.can_have_eddies else 0
    if currents.eddies:
        unknowns, patterns = currents.eddies.unknowns * finer + new_cells, len(currents.eddy_course)
    vectors = unknowns * patterns * (3 * _SINGLE * MOST_RATES + _SEARCHED * _DOUBLE)
    return _ALLOCATOR * (_LIBRARIES + for_parts(memory_bytes) + _for_samples(run, solution) + flows + on_grid + vectors)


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
