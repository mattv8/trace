"""R, L and C of a net on one layer over an endless plane, from the board's own copper on a raster.

Nothing here knows tracks, nodes or networks: only which cells hold copper of the net, and which hold other copper.

- Resistance: sheet current between ideal areas in the pads.
- Inductance: bars between neighbouring cells with their images in the plane. Either the current stores the least energy while
  all other copper is closed to the plane everywhere, or it divides like direct current without other copper.
- Capacitance: charge on both faces of all copper in air, with other copper grounded or absent.

The error of L and C falls with the pitch, so two rasters give a value without it.
"""

import math
from dataclasses import dataclass
from functools import cache

import numpy as np
import parasitics_reference as reference
from shapely import contains_xy
from shapely.geometry import Polygon, box
from shapely.ops import unary_union

from tracecad.sim.parasitics.layout import Layout, Pad

MU0, EPS0 = reference.MU0, reference.EPS0
_AROUND_MM = 1.2  # Other copper further away does not count.


@dataclass(frozen=True)
class Copper:
    """Cells on one layer, with the heights of both faces over the plane in mm."""

    cells: np.ndarray
    lower: float
    upper: float

    @property
    def middle(self) -> float:
        return (self.lower + self.upper) / 2


class Raster:
    """The copper of a board around one net, cut into square cells."""

    def __init__(self, layout: Layout, net: str, layer: str, plane: str, pitch: float):
        stack, self.pitch = layout.stack, pitch
        shapes = {name: {own: unary_union([shape.area for shape in layout.copper if shape.layer == name and (shape.net == net) == own])
                         for own in (True, False)} for name in stack.names}
        self.outline = shapes[layer][True]
        surface = stack.layers[plane][0]
        x0, y0, x1, y1 = self.outline.bounds
        columns, rows = ((np.arange(math.floor((low - _AROUND_MM) / pitch), math.ceil((high + _AROUND_MM) / pitch)) + 0.5) * pitch
                         for low, high in ((x0, x1), (y0, y1)))
        self._x, self._y = np.meshgrid(columns, rows, indexing="ij")
        faces = {name: (surface - depth - thick, surface - depth) for name, (depth, thick) in stack.layers.items() if depth < surface}
        self.own = Copper(self.cells(self.outline), *faces[layer])
        others = (Copper(self.cells(shapes[name][False]), *ends) for name, ends in faces.items())
        self.others = [copper for copper in others if copper.cells.any()]
        self._thickness = stack.layers[layer][1]

    def cells(self, area) -> np.ndarray:
        return contains_xy(area, self._x, self._y)

    def inductance(self, contacts: list[Polygon], settled: bool) -> np.ndarray:
        """H of the loops from the first contact to every other one. Without `settled`, current divides like direct current."""
        own, others = self.own.cells, self.others if settled else []
        bars = [(axis, copper.middle, np.argwhere(copper.cells[:-1] & copper.cells[1:] if axis == 0 else copper.cells[:, :-1] & copper.cells[:, 1:]))
                for copper in (self.own, *others) for axis in (0, 1)]
        partial = _assembled([found for _, _, found in bars], lambda a, b: self._between_bars(bars[a], bars[b]))
        index = -np.ones(own.shape, int)
        index[own] = np.arange(own.sum())
        incidence, start = np.zeros((own.sum(), len(partial))), 0
        for axis, _, found in bars[:2]:
            columns = np.arange(start, start := start + len(found))
            incidence[index[tuple(found.T)], columns] = 1
            incidence[index[tuple((found + (1 - axis, axis)).T)], columns] = -1
        first, *further = (self._covered(contact) for contact in contacts)
        injected = np.stack([first - other for other in further], axis=1)
        weight = partial / partial.max() if settled else np.eye(len(partial))
        system = np.block([[weight, -incidence.T], [incidence, 1e-10 * np.eye(own.sum())]])
        currents = np.linalg.solve(system, np.concatenate([np.zeros((len(partial), injected.shape[1])), injected]))[:len(partial)]
        return currents.T @ partial @ currents

    def _covered(self, contact: Polygon) -> np.ndarray:
        """The share of every cell of the net in the current through a rectangular contact, by the area that both share."""
        x0, y0, x1, y1 = contact.bounds
        wide, high = (np.clip(np.minimum(places + self.pitch / 2, last) - np.maximum(places - self.pitch / 2, first), 0, None)
                      for places, first, last in ((self._x, x0, x1), (self._y, y0, y1)))
        area = (wide * high)[self.own.cells]
        return area / area.sum()

    def _between_bars(self, one: tuple, other: tuple) -> np.ndarray:
        (axis, height, cells), (other_axis, other_height, others) = one, other
        if axis != other_axis:
            return np.zeros((len(cells), len(others)))
        shape = self.own.cells.shape if axis == 0 else self.own.cells.shape[::-1]
        along, aside = (np.abs(cells[:, None, k] - others[None, :, k]) for k in (axis, 1 - axis))
        near, image = (_bars(shape, self.pitch, round(apart, 6), self._thickness) for apart in (abs(height - other_height), height + other_height))
        return near[along, aside] - image[along, aside]

    def capacitance(self, grounded: bool) -> float:
        """F of the net against the plane and, if `grounded`, all other copper."""
        faces = [(copper, height) for copper in (self.own, *(self.others if grounded else [])) for height in (copper.lower, copper.upper)]
        found = [np.argwhere(copper.cells) for copper, _ in faces]

        def between(a: int, b: int) -> np.ndarray:
            offsets = (np.abs(found[a][:, None, k] - found[b][None, :, k]) for k in (0, 1))
            place = tuple(offsets)
            near, image = (_panels(self.own.cells.shape, self.pitch, round(apart, 6)) for apart in
                           (abs(faces[a][1] - faces[b][1]), faces[a][1] + faces[b][1]))
            return near[place] - image[place]

        own = np.concatenate([np.full(len(cells), copper is self.own) for (copper, _), cells in zip(faces, found)])
        charge = np.linalg.solve(_assembled(found, between), own.astype(float))
        return float(charge[own].sum()) * 4 * math.pi * EPS0 * self.pitch**2 * 1e-3


def _assembled(groups: list[np.ndarray], between) -> np.ndarray:
    ends = np.cumsum([0, *map(len, groups)])
    matrix = np.zeros((ends[-1], ends[-1]))
    for a in range(len(groups)):
        for b in range(a + 1):
            block = between(a, b)
            matrix[ends[a]:ends[a + 1], ends[b]:ends[b + 1]] = block
            matrix[ends[b]:ends[b + 1], ends[a]:ends[a + 1]] = block.T
    return matrix


@cache
def _bars(shape: tuple[int, int], pitch: float, apart: float, thickness: float) -> np.ndarray:
    """Mutual inductance in H of bars as long and wide as a cell, by their cells along and across, `apart` in height."""
    along, across = (np.broadcast_to(places, shape) for places in (np.arange(shape[0])[:, None] * pitch, np.arange(shape[1])[None, :] * pitch))
    size, total = np.full(shape, pitch), np.zeros(shape)
    # The mean over both widths.
    for shift in (np.arange(16) - 7.5) / 8 * pitch:
        total += (1 - abs(shift) / pitch) / 8 * reference._parallel_filaments(size, size, along, np.hypot(across + shift, apart))
    if not apart:
        itself = np.full(shape[0], math.exp(-1.5) * (pitch + thickness))
        total[:, 0] = reference._parallel_filaments(size[:, 0], size[:, 0], along[:, 0], itself)
    return total


@cache
def _panels(shape: tuple[int, int], pitch: float, apart: float) -> np.ndarray:
    """The integral of 1/r over one cell in mm, seen from the middle of another, by the cells between them."""
    def corner(x: np.ndarray, y: np.ndarray) -> np.ndarray:
        value = x * np.arcsinh(y / np.maximum(np.hypot(x, apart), 1e-12)) + y * np.arcsinh(x / np.maximum(np.hypot(y, apart), 1e-12))
        return value - (apart * np.arctan(x * y / (apart * np.sqrt(x**2 + y**2 + apart**2))) if apart else 0.0)

    x, y, half = np.arange(shape[0])[:, None] * pitch, np.arange(shape[1])[None, :] * pitch, pitch / 2
    return corner(x + half, y + half) - corner(x - half, y + half) - corner(x + half, y - half) + corner(x - half, y - half)


def contact(pad: Pad, share: float = 0.75) -> Polygon:
    """Where a component touches the middle of its pad."""
    x0, y0, x1, y1 = pad.shape.bounds
    (x, y), across, down = pad.center, share * (x1 - x0) / 2, share * (y1 - y0) / 2
    return box(x - across, y - down, x + across, y + down)


def without_pitch(value, pitch: float):
    """The value of a raster at no pitch at all, from this one and one half as wide."""
    return 2 * value(pitch / 2) - value(pitch)
