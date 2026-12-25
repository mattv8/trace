"""The copper of a filled board, net by net. A net with copper that cannot be drawn is left out and named; the others stay."""

import hashlib
import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path

import sexpdata
import shapely
from shapely.geometry import LineString
from shapely.geometry import Point as Location
from shapely.geometry.base import BaseGeometry

from tracecad.sim.parasitics import kicad, outlines
from tracecad.sim.parasitics.kicad import Point
from tracecad.sim.parasitics.stack import Stackup, number
from tracecad.sim.parity import (
    UNLISTED_PADS,
    _children,
    _net_table,
    _pad_net,
    _reference,
    board_parity,
)

Pin = tuple[str, str]

_CURVE_MM = 0.005
_QUARTER = 5  # Lines per quarter of a circle. More would multiply the triangles and not the accuracy.


def disc(at: Point, radius: float) -> BaseGeometry:
    """A polygon with the area of the circle."""
    turn = math.pi / 2 / _QUARTER
    return Location(at).buffer(radius * math.sqrt(turn / math.sin(turn)), quad_segs=_QUARTER)


@dataclass(frozen=True)
class Track:
    line: LineString
    layer: str
    width: float

    @property
    def area(self) -> BaseGeometry:
        return self.line.buffer(self.width / 2, quad_segs=_QUARTER)


@dataclass(frozen=True)
class Pad:
    """One pad of a part, or all that share a number and touch the same net."""

    pin: Pin
    at: Point
    layers: tuple[str, ...]
    shape: BaseGeometry


@dataclass(frozen=True)
class Barrel:
    """A plated hole through these copper layers. A slot counts as round with its narrower side."""

    at: Point
    drill: float
    layers: tuple[str, ...]


@dataclass
class Net:
    """`other` holds copper that is neither a straight track, a pad nor a fill: curves, rings and teardrops."""

    name: str
    tracks: list[Track] = field(default_factory=list)
    pads: dict[Pin, Pad] = field(default_factory=dict)
    barrels: list[Barrel] = field(default_factory=list)
    other: dict[str, list[BaseGeometry]] = field(default_factory=dict)
    fills: dict[str, BaseGeometry] = field(default_factory=dict)


@dataclass(frozen=True)
class Board:
    sha256: str
    stack: Stackup
    nets: dict[str, Net]
    refused: dict[str, str]
    bounds: tuple[float, float, float, float]
    ground: str | None

    @classmethod
    def read(cls, design: dict, path: Path, stack: Stackup) -> "Board":
        findings = board_parity(design, path)
        if errors := [finding["message"] for finding in findings if finding.get("code") != UNLISTED_PADS]:
            raise ValueError(errors[0])
        data = path.read_bytes()
        root = sexpdata.loads(data.decode("utf-8"))
        kicad.compare_stack(root, stack)
        reader = _Reader(root, stack)
        reader.read()
        return cls(hashlib.sha256(data).hexdigest(), stack, reader.nets, reader.refused, reader.bounds(),
                   (design.get("simulation_spec") or {}).get("ground"))


def layers_of(path: Path) -> tuple[list[str], float]:
    """Copper layers from the top down as the board file names them, and its thickness in mm."""
    root = sexpdata.loads(path.read_text("utf-8"))
    names = [str(entry[1]) for table in _children(root, "layers") for entry in table[1:]
             if isinstance(entry, list) and len(entry) > 1 and str(entry[1]).endswith(".Cu")]
    thickness = [number(value[1]) for general in _children(root, "general") for value in _children(general, "thickness")]
    if not names:
        raise ValueError("the board names no copper layers")
    return names, thickness[0] if thickness else 1.6


class _Reader:
    def __init__(self, root: list, stack: Stackup):
        self._root, self._stack = root, stack
        self._table = _net_table(root)
        self._footprints = _children(root, "footprint")
        self.nets: dict[str, Net] = {}
        self.refused: dict[str, str] = {}
        self._names = self._table or {name: name for name in self._written_names()}

    def _written_names(self) -> set[str]:
        """KiCad 10 writes the names of nets without a table."""
        items = chain(*(_children(self._root, kind) for kind in ("segment", "arc", "via", "zone")),
                      *(_children(footprint, kind) for footprint in self._footprints for kind in ("pad", "zone")))
        return {net[-1] for item in items for net in _children(item, "net") if isinstance(net[-1], str) and net[-1]}

    def read(self) -> None:
        for kind, add in (("segment", self._segment), ("arc", self._arc), ("via", self._via), ("zone", self._zone)):
            for item in _children(self._root, kind):
                self._add(kind, item, add)
        for footprint in self._footprints:
            for pad in _children(footprint, "pad"):
                self._add("pad", pad, lambda net, item, place=footprint: self._pad(net, item, place))
            for zone in _children(footprint, "zone"):
                self._add("zone", zone, self._zone)
        for name in self.refused:
            self.nets.pop(name, None)
        for net in self.nets.values():
            net.fills = {layer: shapely.union_all(areas) for layer, areas in net.fills.items()}

    def _add(self, kind: str, item: list, add: Callable[[Net, list], None]) -> None:
        name = self._net_of(kind, item)
        if not name or name in self.refused:
            return
        try:
            add(self.nets.setdefault(name, Net(name)), item)
        except (ValueError, IndexError, TypeError) as problem:
            self.refused[name] = f"{name} has a {kind} that cannot be calculated: {problem}"

    def _net_of(self, kind: str, item: list) -> str:
        if kind == "pad":
            return _pad_net(item, self._table)
        if kind == "zone":
            return kicad.zone_net(item, self._names)
        return kicad.routed_net(item, self._names) if _children(item, "net") else ""

    def _segment(self, net: Net, item: list) -> None:
        line = LineString([kicad.coordinate(item, "start"), kicad.coordinate(item, "end")])
        width = self._width(item)
        if line.length:
            net.tracks.append(Track(line, self._layer(item), width))
        else:
            net.other.setdefault(self._layer(item), []).append(disc(line.coords[0], width / 2))

    def _arc(self, net: Net, item: list) -> None:
        net.other.setdefault(self._layer(item), []).append(outlines.arc(item).simplify(_CURVE_MM).buffer(self._width(item) / 2, quad_segs=_QUARTER))

    def _via(self, net: Net, item: list) -> None:
        ends, layers = kicad.only(item, "layers")[1:], self._stack.layers
        if len(ends) != 2 or any(layer not in layers for layer in ends):
            raise ValueError("unknown layers")
        at, size, drill = (kicad.coordinate(item, "at"), number(kicad.only(item, "size")[1]), number(kicad.only(item, "drill")[1]))
        if not 0 < drill < size:
            raise ValueError("its hole is not smaller than its ring")
        span = self._stack.between(*sorted((layers[ends[0]][0], layers[ends[1]][0])))
        self._ring(net, item, disc(at, size / 2), Barrel(at, drill, tuple(span)))

    def _ring(self, net: Net, item: list, ring: BaseGeometry, barrel: Barrel) -> None:
        """KiCad can leave out rings where nothing connects. Then only copper that reaches the hole conducts."""
        inner = kicad.is_set(item, "remove_unused_layers") or kicad.is_set(item, "start_end_only")
        outer = kicad.is_set(item, "remove_unused_layers") and not kicad.is_set(item, "keep_end_layers")
        for layer in barrel.layers:
            if not (outer if layer in (barrel.layers[0], barrel.layers[-1]) else inner):
                net.other.setdefault(layer, []).append(ring)
        net.barrels.append(barrel)

    def _pad(self, net: Net, item: list, footprint: list) -> None:
        if str(item[2]) == "np_thru_hole":
            return
        at = kicad.pad_center(footprint, item)
        layers = tuple(kicad.copper_layers(item, self._stack.names))
        if not layers:
            return
        shape = outlines.pad_area(item, at).simplify(_CURVE_MM)
        if str(item[2]) == "thru_hole":
            net.barrels.append(Barrel(at, min(outlines.drill(item)), layers))
        pin = (_reference(footprint) or "", str(item[1]))
        if pin in net.pads:
            known = net.pads[pin]
            layers = tuple(name for name in self._stack.names if name in {*layers, *known.layers})
            net.pads[pin] = Pad(pin, known.at, layers, known.shape.union(shape))
        else:
            net.pads[pin] = Pad(pin, at, layers, shape)

    def _zone(self, net: Net, item: list) -> None:
        polygons = _children(item, "filled_polygon")
        if not polygons:
            raise ValueError("it is not filled")
        if any(str(flag[1]) == "yes" for flag in _children(item, "filled_areas_thickness")):
            raise ValueError("its fill relies on the width of its outline, as before KiCad 7")
        for polygon in polygons:
            place = net.other.setdefault(self._layer(polygon), []) if kicad.is_teardrop(item) else net.fills.setdefault(self._layer(polygon), [])
            place.append(kicad.solid(polygon))

    def _layer(self, item: list) -> str:
        name = kicad.layer(item)
        if name not in self._stack.layers:
            raise ValueError(f"unknown layer {name}")
        return name

    @staticmethod
    def _width(item: list) -> float:
        width = number(kicad.only(item, "width")[1])
        if width <= 0:
            raise ValueError("its width is not positive")
        return width

    def bounds(self) -> tuple[float, float, float, float]:
        """Around the board's edge and all copper."""
        boxes = [shape.bounds for shape in self._edges()]
        for net in self.nets.values():
            boxes += [track.area.bounds for track in net.tracks]
            boxes += [shape.bounds for shape in chain(*net.other.values(), net.fills.values(), (pad.shape for pad in net.pads.values()))]
        if not boxes:
            raise ValueError("the board has no copper that can be calculated")
        left, top, right, bottom = zip(*boxes)
        return min(left), min(top), max(right), max(bottom)

    def _edges(self) -> Iterator[BaseGeometry]:
        for item in self._root:
            if isinstance(item, list) and item and str(item[0]).startswith("gr_") and any(
                    "Edge.Cuts" in names[1:] for names in _children(item, "layer")):
                try:
                    yield outlines.drawn(item)
                except ValueError:
                    continue
