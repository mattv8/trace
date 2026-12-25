"""What a calculation will need of the memory, from the sizes of its arrays. Nothing here looks at the memory in use, or the mesh
of a run would depend on chance."""

import ctypes
from collections.abc import Iterator, Mapping
from dataclasses import fields, is_dataclass

import numpy as np
from scipy import sparse

from .response import MOST_RATES
from .run import Run
from .solution import Solution

_LIBRARIES = 250 * 2**20  # The program with its libraries and the board.
_FOR_PARTS = 0.2  # Share of the memory for what works side by side.
_SINGLE, _DOUBLE = 4, 8  # Bytes of a number.
_SEARCHED = 8  # Vectors over all unknowns that a solution at one rate works with.
_M_MMAP_THRESHOLD, _M_ARENA_MAX = -3, -8  # As malloc.h numbers them.
_COURSES, _PAD_COURSES = 7, 2  # Copies of all patterns and of the voltages at all pads, over all samples.
_ALLOCATOR = 1.15  # What the program holds against what its arrays need.


def return_what_is_freed() -> None:
    """glibc keeps a heap for every few threads, and large arrays in them once some were freed. On eight threads that is half a
    gigabyte more than the arrays need."""
    if mallopt := getattr(ctypes.CDLL(None), "mallopt", None):
        mallopt(_M_ARENA_MAX, 2)
        mallopt(_M_MMAP_THRESHOLD, 4 * 2**20)


def for_parts(memory_bytes: float) -> float:
    return _FOR_PARTS * memory_bytes


def for_pictures(run: Run, solution: Solution, memory_bytes: float) -> float:
    """What the pictures of a solution may hold beside it."""
    return memory_bytes / _ALLOCATOR - _LIBRARIES - for_parts(memory_bytes) - _for_samples(run, solution) - _held(solution)


def _for_samples(run: Run, solution: Solution) -> float:
    """The record, and what works on all of its samples: courses are copied to be reduced, and every pad gets its voltage."""
    pads = sum(len(net.pads) for net in run.board.nets.values())
    return _held([run.record, run.amperes]) + (_COURSES * len(solution.course) + _PAD_COURSES * pads) * len(solution.axis) * solution.course.itemsize


def needed(run: Run, solution: Solution, pitch: float, divisions: int, memory_bytes: float) -> float:
    """The most that a finer mesh will hold, from the solution on a coarser one."""
    currents = solution.currents
    finer = (solution.copper.grid.pitch / pitch) ** 2
    flows = sum(_held(net.flow.meshes) * max(1.0, divisions / solution.copper.divisions) + _held(net.flow.planes) * finer for net in currents.nets)
    vectors = 0.0
    if currents.eddies:
        patterns = len(currents.eddy_course)
        vectors = currents.eddies.unknowns * finer * patterns * (3 * _SINGLE * MOST_RATES + _SEARCHED * _DOUBLE)
    return _ALLOCATOR * (_LIBRARIES + for_parts(memory_bytes) + _for_samples(run, solution) + flows + vectors)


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
    elif is_dataclass(item):
        for each in fields(item):
            yield from _arrays(getattr(item, each.name))
