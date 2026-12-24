"""The copper of one KiCad board, refusing geometry the extractor cannot represent."""

import hashlib
import math
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import sexpdata
from shapely.geometry import LineString
from shapely.geometry import Point as Location
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.prepared import prep

from tracecad.sim.parity import (
    UNLISTED_PADS,
    _children,
    _net_table,
    _pad_net,
    _reference,
    board_parity,
)

from . import kicad
from .kicad import Point
from .stack import Stackup, number

Pin = tuple[str, str]


class UnsupportedCopper(ValueError):
    """Copper of the net that is neither a straight track, a via nor a simple pad."""


@dataclass(frozen=True)
class Pad:
    pin: Pin
    center: Point
    layers: tuple[str, ...]
    shape: BaseGeometry
    drill: float | None


@dataclass(frozen=True)
class Track:
    start: Point
    end: Point
    layer: str
    width: float

    @property
    def length(self) -> float:
        return math.dist(self.start, self.end)

    @property
    def line(self) -> LineString:
        return LineString([self.start, self.end])


@dataclass(frozen=True)
class Via:
    at: Point
    size: float
    drill: float
    layers: tuple[str, ...]


@dataclass(frozen=True)
class Shape:
    """Copper of one net on one layer."""

    net: str
    layer: str
    area: BaseGeometry


class Layout:
    """One parsed board, bound to its exact bytes, whose pads match the design."""

    def __init__(self, design: dict, board: Path, stack: Stackup):
        findings = board_parity(design, board)
        if any(finding.get("severity") != "warning" or finding.get("code") != UNLISTED_PADS for finding in findings):
            raise ValueError("board parity findings")
        data = board.read_bytes()
        root = sexpdata.loads(data.decode("utf-8"))
        # Ensure parity was evaluated against exactly the bytes used here.
        if board_parity(design, board) != findings or board.read_bytes() != data:
            raise ValueError("board changed during parity check")
        self.sha256 = hashlib.sha256(data).hexdigest()
        self.warnings = [finding["message"] for finding in findings]
        self.stack = stack
        self._root = root
        kicad.compare_stack(root, stack)
        kicad.reject_copper_artwork(root, "gr_")
        self._table = _net_table(root)
        # KiCad 10 writes named routes without a table and may name disconnected pads separately.
        self._nets = self._table or {net: net for part in design["components"] for net in part["pins"].values() if net}
        self._footprints = _children(root, "footprint")
        for footprint in self._footprints:
            kicad.reject_copper_artwork(footprint, "fp_")
        self._zones = [(kicad.zone_net(zone, self._nets), zone) for container in (*self._footprints, root)
                       for zone in _children(container, "zone")]

    def distinct_pads(self, net: str) -> dict[Pin, Pad]:
        """Every pad of a net, refusing shapes and repeated numbers the extractor cannot represent."""
        pads = [self._pad(footprint, pad, net) for footprint, pad in self._net_pads(net)]
        pins = {pad.pin: pad for pad in pads}
        if len(pins) != len(pads):
            raise ValueError("duplicate pad")
        return pins

    def simple_pads(self, net: str) -> list[Pad]:
        """The pads of a net that the extractor can represent, where missing ones only leave out a parallel path."""
        pads = []
        for footprint, pad in self._net_pads(net):
            try:
                pads.append(self._pad(footprint, pad, net))
            except ValueError:
                continue
        return pads

    def nearest_pad(self, net: str, reference: str, point: Point, number: str | None = None) -> Pad | None:
        """The component's pad of a net closest to a point, or its closest pad with this number."""
        found = [(math.dist(kicad.pad_center(footprint, pad), point), str(pad[1]), footprint, pad)
                 for footprint, pad in self._net_pads(net)
                 if _reference(footprint) == reference and number in (None, pad[1])]
        if not found:
            return None
        _, _, footprint, pad = min(found, key=lambda item: item[:2])
        return self._pad(footprint, pad, net)

    def tracks(self, net: str) -> list[Track]:
        if any(self._owns(item, net) for item in _children(self._root, "arc")):
            raise UnsupportedCopper(f"{net} has curved tracks")
        return [self._track(item) for item in _children(self._root, "segment") if self._owns(item, net)]

    def vias(self, net: str) -> list[Via]:
        vias: dict[Point, Via] = {}
        for item in _children(self._root, "via"):
            if self._owns(item, net):
                via = self._via(item)
                if via.at in vias:
                    raise ValueError("duplicate via")
                vias[via.at] = via
        return list(vias.values())

    def refuse_zones(self, net: str) -> None:
        """Poured copper has no centre line to extract."""
        for owner, zone in self._zones:
            if owner == net:
                raise UnsupportedCopper(f"{net} has {'teardrops' if kicad.is_teardrop(zone) else 'a copper zone'}")

    def fills(self) -> list[Shape]:
        """Filled zone copper per net and layer. Refuses zones whose fill is absent, stale or not solid."""
        shapes: dict[tuple[str, str], list[BaseGeometry]] = {}
        for net, zone in self._zones:
            if not net:
                continue
            filled = _children(zone, "filled_polygon")
            if not filled:
                raise ValueError(f"the {net} zone is not filled; use the board saved by the native checks")
            if not kicad.is_solid_fill(zone):
                raise ValueError(f"the {net} zone is not a solid fill")
            outline = kicad.zone_outline(zone).buffer(1e-3)
            for polygon in filled:
                area = kicad.solid(polygon)
                if not outline.covers(area):
                    raise ValueError(f"the {net} fill leaves its zone outline; refill the zones")
                shapes.setdefault((net, kicad.layer(polygon)), []).append(area)
        fills = [Shape(net, layer, unary_union(areas)) for (net, layer), areas in shapes.items()]
        self._refuse_stale(fills)
        return fills

    def shapes(self) -> Iterator[Shape]:
        """Every track, hole and surface pad on the board as copper on its layers."""
        for item in _children(self._root, "segment"):
            track = self._track(item)
            yield Shape(kicad.routed_net(item, self._nets), track.layer, track.line.buffer(track.width / 2))
        for net, center, radius, layers in self._holes():
            for layer in layers:
                yield Shape(net, layer, Location(center).buffer(radius))
        for footprint, pad in self._all_pads():
            if str(pad[2]) == "smd":
                area = kicad.pad_area(pad, kicad.pad_center(footprint, pad))
                for layer in kicad.only(pad, "layers")[1:]:
                    if layer in self.stack.layers:
                        yield Shape(_pad_net(pad, self._table), layer, area)

    def refuse_shorts(self, net: str) -> None:
        """Copper that touches another net's belongs to neither circuit."""
        own: dict[str, list[BaseGeometry]] = {}
        others = []
        for shape in self.shapes():
            if shape.net == net:
                own.setdefault(shape.layer, []).append(shape.area)
            else:
                others.append(shape)
        joined = {layer: prep(unary_union(areas)) for layer, areas in own.items()}
        for shape in others:
            if shape.layer in joined and joined[shape.layer].intersects(shape.area):
                raise ValueError(f"{net} touches {shape.net or 'a loose pad'} on {shape.layer}; "
                                 "the board breaks its own rules")

    def _refuse_stale(self, fills: list[Shape]) -> None:
        """A current fill keeps clear of every other net's holes and tracks on its layer."""
        others = list(self.shapes())
        for fill in fills:
            for shape in others:
                if shape.layer == fill.layer and shape.net != fill.net and shape.area.intersects(fill.area):
                    raise ValueError(f"the {fill.net} fill on {fill.layer} touches {shape.net or 'a loose pad'}; "
                                     "refill the zones")

    def _holes(self) -> Iterator[tuple[str, Point, float, tuple[str, ...]]]:
        for item in _children(self._root, "via"):
            via = self._via(item)
            yield kicad.routed_net(item, self._nets), via.at, via.size / 2, via.layers
        for footprint, pad in self._all_pads():
            if str(pad[2]) == "thru_hole":
                # An unused inner ring may be absent, so only the hole itself is certain.
                drill = max(number(value) for value in kicad.only(pad, "drill")[1:] if type(value) in (int, float))
                yield (_pad_net(pad, self._table), kicad.pad_center(footprint, pad), drill / 2,
                       tuple(self.stack.names))

    def _net_pads(self, net: str) -> Iterator[tuple[list, list]]:
        return ((footprint, pad) for footprint, pad in self._all_pads() if _pad_net(pad, self._table) == net)

    def _all_pads(self) -> Iterator[tuple[list, list]]:
        for footprint in self._footprints:
            for pad in _children(footprint, "pad"):
                yield footprint, pad

    def _owns(self, item: list, net: str) -> bool:
        return kicad.routed_net(item, self._nets) == net

    def _pad(self, footprint: list, pad: list, net: str) -> Pad:
        if len(pad) < 4 or str(pad[2]) not in {"smd", "thru_hole"} or str(pad[3]) not in kicad.PAD_SHAPES:
            raise ValueError(f"unsupported {net} pad")
        through = str(pad[2]) == "thru_hole"
        if (any(_children(pad, name) for name in ("rect_delta", "primitives", "offset", "padstack"))
                or bool(_children(pad, "drill")) != through):
            raise ValueError("unsupported pad geometry")
        if kicad.layer(footprint) != "F.Cu":
            raise ValueError("back-side footprint transform unsupported")
        center = kicad.pad_center(footprint, pad)
        shape = kicad.pad_shape(pad, center)
        layers = [name for name in kicad.only(pad, "layers")[1:] if isinstance(name, str) and name.endswith(".Cu")]
        if through and layers in (["*.Cu"], ["F.Cu", "B.Cu"]):
            layers = self.stack.names
        if any(name not in self.stack.layers for name in layers) or (len(layers) < 2 if through else len(layers) != 1):
            raise ValueError("unsupported pad layers")
        return Pad((_reference(footprint), pad[1]), center, tuple(layers), shape,
                   self._pad_drill(pad) if through else None)

    @staticmethod
    def _pad_drill(pad: list) -> float:
        drill = kicad.only(pad, "drill")
        if len(drill) != 2 or number(drill[1]) <= 0:
            raise ValueError("unsupported pad geometry")
        return number(drill[1])

    def _track(self, item: list) -> Track:
        track = Track(kicad.coordinate(item, "start"), kicad.coordinate(item, "end"), kicad.layer(item),
                      number(kicad.only(item, "width")[1]))
        if track.layer not in self.stack.layers or track.width <= 0 or track.start == track.end:
            raise ValueError("invalid segment")
        return track

    def _via(self, item: list) -> Via:
        if _children(item, "padstack") or _children(item, "backdrill"):
            raise ValueError("unsupported via geometry")
        ends = kicad.only(item, "layers")[1:]
        layers = self.stack.layers
        if len(ends) != 2 or any(layer not in layers for layer in ends) or ends[0] == ends[1]:
            raise ValueError("invalid via layers")
        drill, size = number(kicad.only(item, "drill")[1]), number(kicad.only(item, "size")[1])
        if drill <= 0 or size <= drill + 2 * self.stack.via_plating_mm:
            raise ValueError("invalid via geometry")
        span = self.stack.between(*sorted((layers[ends[0]][0], layers[ends[1]][0])))
        return Via(kicad.coordinate(item, "at"), size, drill, tuple(span))
