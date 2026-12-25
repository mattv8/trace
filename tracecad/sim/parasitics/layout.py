"""The copper of one KiCad board, refusing geometry the extractor cannot represent."""

import hashlib
import math
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from functools import cached_property
from itertools import chain, pairwise
from pathlib import Path
from typing import NamedTuple, TypeVar

import sexpdata
import shapely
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

from . import kicad, outlines
from .kicad import Point
from .pours import Cut, Place, Shape, saved_fills
from .stack import Stackup, number

Pin = tuple[str, str]
Result = TypeVar("Result")


class UnsupportedCopper(ValueError):
    """Copper of the net that is neither a straight track, a via nor a simple pad."""


@dataclass(frozen=True)
class Pad:
    pin: Pin
    center: Point
    layers: tuple[str, ...]
    shape: BaseGeometry
    drill: float | None

    @property
    def sides(self) -> tuple[float, float]:
        """Length and width of the rectangle with the pad's area and proportions."""
        corners = list(self.shape.minimum_rotated_rectangle.exterior.coords)
        first, second = math.dist(corners[0], corners[1]), math.dist(corners[1], corners[2])
        shrink = math.sqrt(self.shape.area / (first * second))
        return max(first, second) * shrink, min(first, second) * shrink

    @property
    def middle_line(self) -> tuple[Point, Point]:
        """Ends of the line that divides that rectangle along its length."""
        corners = list(self.shape.minimum_rotated_rectangle.exterior.coords)
        a, b = max(pairwise(corners[:3]), key=lambda ends: math.dist(*ends))
        scale = self.sides[0] / math.dist(a, b) / 2
        dx, dy = (b[0] - a[0]) * scale, (b[1] - a[1]) * scale
        x, y = self.center
        return (x - dx, y - dy), (x + dx, y + dy)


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


class Hole(NamedTuple):
    """A plated hole. Of a slot, `drill` is the narrower side."""

    net: str
    at: Point
    drill: float
    upper: str
    lower: str


class Layout:
    """One parsed board, bound to its exact bytes, whose pads match the design."""

    def __init__(self, design: dict, board: Path, stack: Stackup):
        self.design = design
        self._known: dict[tuple[Callable, str], object] = {}
        try:
            root, data, findings = _read(design, board)
        except RecursionError:
            raise ValueError("the board file is nested too deeply") from None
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

    def once(self, work: Callable[["Layout", str], Result], net: str) -> Result:
        """What a function of this board and a net gives, calculated the first time only."""
        if (work, net) not in self._known:
            self._known[work, net] = work(self, net)
        return self._known[work, net]

    def refuse_unknown_copper(self) -> None:
        """Copper anywhere on the board that belongs to no net, and holes whose copper differs between layers."""
        for container in (self._root, *self._footprints):
            kicad.reject_other_copper(container)
        for footprint in self._footprints:
            kicad.reject_copper_artwork(footprint, "fp_")
        for name, items in (("via", _children(self._root, "via")), ("pad", (pad for _, pad in self._all_pads()))):
            if any(kicad.varies_by_layer(item) for item in items):
                raise ValueError(f"unsupported {name} geometry")

    def distinct_pads(self, net: str) -> dict[Pin, Pad]:
        """Every pad of a net, refusing shapes and repeated numbers the extractor cannot represent."""
        return _distinct(self._pad(footprint, pad, net) for footprint, pad in self._net_pads(net))

    def surface_pads(self, net: str) -> dict[Pin, Pad]:
        """Every pad of a net that has surface pads and tracks alone. Names the first obstacle in the file's order."""
        pads = {}
        for footprint in self._footprints:
            kicad.reject_copper_artwork(footprint, "fp_")
            self._refuse_zones(net, footprint)
            pads.update(_distinct(self._pad(footprint, pad, net, ("smd",), cut_corners=False) for pad in _children(footprint, "pad")
                                  if _pad_net(pad, self._table) == net))
        return pads

    def lands(self, net: str) -> dict[str, list[BaseGeometry]]:
        """The pads and rings of a net on every layer. Those that touch are one piece."""
        shapes: dict[str, list[BaseGeometry]] = {}
        for pad in self.simple_pads(net):
            for layer in pad.layers:
                shapes.setdefault(layer, []).append(pad.shape)
        for via in self.vias(net):
            for layer in via.layers:
                shapes.setdefault(layer, []).append(kicad.widened(Location(via.at), via.size / 2))
        joined = ((layer, unary_union(areas)) for layer, areas in shapes.items())
        return {layer: list(getattr(area, "geoms", [area])) for layer, area in joined}

    def joined(self, net: str) -> dict[str, BaseGeometry]:
        """All copper of a net without its zones, as one shape on every layer."""
        return {layer: unary_union([shape.area for shape in self.copper if (shape.net, shape.layer) == (net, layer)])
                for layer in self.stack.names}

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
        for container in (*self._footprints, self._root):
            self._refuse_zones(net, container)

    def _refuse_zones(self, net: str, container: list) -> None:
        for owner, zone in self._zones(container):
            if owner == net:
                raise UnsupportedCopper(f"{net} has {'teardrops' if kicad.is_teardrop(zone) else 'a copper zone'}")

    def _zones(self, container: list) -> Iterator[tuple[str, list]]:
        """Zones of the board or of a footprint, whose zones also have board coordinates."""
        return ((kicad.zone_net(zone, self._nets), zone) for zone in _children(container, "zone"))

    @property
    def fills(self) -> list[Shape]:
        """Filled zone copper per net and layer as saved. Refuses fills that are absent, not solid, or contradict the file."""
        return self._saved_fills[0]

    def doubts(self, net: str, layer: str) -> list[str]:
        """What is doubtful about the fill of a net on a layer."""
        return self._saved_fills[1].get((net, layer), [])

    @cached_property
    def _saved_fills(self) -> tuple[list[Shape], dict[Place, list[str]]]:
        zones = chain.from_iterable(map(self._zones, (*self._footprints, self._root)))
        return saved_fills(zones, self.stack.names, self.copper, self.cuts)

    @cached_property
    def copper(self) -> list[Shape]:
        """Every track, ring and pad on the board as copper on its layers."""
        return [*self._routed(), *self._rings(), *self._surface_pads()]

    @cached_property
    def plated(self) -> list[Hole]:
        """Every plated hole with the layers between which it conducts."""
        vias = ((item, self._via(item)) for item in _children(self._root, "via"))
        pads = ((pad, kicad.pad_center(footprint, pad)) for footprint, pad in self._all_pads() if str(pad[2]) == "thru_hole")
        ends = self.stack.names[0], self.stack.names[-1]
        return [*(Hole(kicad.routed_net(item, self._nets), via.at, via.drill, via.layers[0], via.layers[-1]) for item, via in vias),
                *(Hole(_pad_net(pad, self._table), center, min(outlines.drill(pad)), *ends) for pad, center in pads)]

    @cached_property
    def cuts(self) -> list[Cut]:
        """Where the board itself ends, on every layer: its milled edges and unplated holes."""
        edges = [outlines.drawn(item) for item in self._root if _is_edge(item, "gr_")]
        edges += [outlines.placed(outlines.drawn(item), footprint) for footprint in self._footprints
                  for item in footprint if _is_edge(item, "fp_")]
        holes = [outlines.hole(pad, kicad.pad_center(footprint, pad)) for footprint, pad in self._all_pads()
                 if str(pad[2]) == "np_thru_hole"]
        return [*(("the board edge", edge) for edge in edges), *(("an unplated hole", hole) for hole in holes)]

    def refuse_shorts(self, net: str) -> None:
        """Copper that touches another net's belongs to neither circuit. Copper that a cut crosses ends there."""
        own: dict[str, list[BaseGeometry]] = {}
        others = []
        for shape in self.copper:
            if shape.net == net:
                own.setdefault(shape.layer, []).append(shape.area)
            else:
                others.append(shape)
        joined = {layer: unary_union(areas) for layer, areas in own.items()}
        shapely.prepare(list(joined.values()))
        for shape in others:
            if shape.layer in joined and shapely.dwithin(joined[shape.layer], shape.area, outlines.TOUCHING_MM):
                shape.refuse_contact(net, f" on {shape.layer}; the board breaks its own rules")
        routed = prep(unary_union([
            *(kicad.widened(track.line, track.width / 2) for track in self.tracks(net)),
            *(kicad.widened(Location(via.at), via.size / 2) for via in self.vias(net)),
            *(kicad.widened(Location(pad.center), pad.drill / 2) for pad in self.simple_pads(net) if pad.drill)]))
        for name, area in self.cuts:
            if routed.intersects(area):
                raise ValueError(f"{name} cuts through {net}")

    def _routed(self) -> Iterator[Shape]:
        for item in _children(self._root, "segment"):
            track = self._track(item)
            yield Shape(kicad.routed_net(item, self._nets), track.layer, kicad.widened(track.line, track.width / 2))
        for item in _children(self._root, "arc"):
            width = number(kicad.only(item, "width")[1])
            yield Shape(kicad.routed_net(item, self._nets), kicad.layer(item), kicad.widened(outlines.arc(item), width / 2))

    def _rings(self) -> Iterator[Shape]:
        """Copper around plated holes. KiCad may leave out an unused ring, but never the hole."""
        plated = []
        for item in _children(self._root, "via"):
            via = self._via(item)
            ring, hole = (kicad.widened(Location(via.at), size / 2) for size in (via.size, via.drill))
            plated.append((item, kicad.routed_net(item, self._nets), ring, hole, via.layers, True, ""))
        for footprint, pad in self._all_pads():
            if str(pad[2]) == "thru_hole":
                center = kicad.pad_center(footprint, pad)
                ring, hole = outlines.pad_area(pad, center), outlines.hole(pad, center)
                plated.append((pad, _pad_net(pad, self._table), ring.union(hole), hole, tuple(self.stack.names),
                               outlines.follows_zones(footprint, pad), _around(footprint, pad)))
        for item, net, ring, hole, layers, follows, around in plated:
            inner = kicad.is_set(item, "remove_unused_layers") or kicad.is_set(item, "start_end_only")
            outer = kicad.is_set(item, "remove_unused_layers") and not kicad.is_set(item, "keep_end_layers")
            for layer in layers:
                may_lack = outer if layer in (layers[0], layers[-1]) else inner
                yield Shape(net, layer, hole if may_lack else ring, follows, "" if may_lack else around)

    def _surface_pads(self) -> Iterator[Shape]:
        for footprint, pad in self._all_pads():
            if str(pad[2]) in {"smd", "connect"}:
                area, follows = outlines.pad_area(pad, kicad.pad_center(footprint, pad)), outlines.follows_zones(footprint, pad)
                yield from (Shape(_pad_net(pad, self._table), layer, area, follows, _around(footprint, pad))
                            for layer in kicad.copper_layers(pad, self.stack.names))

    def _net_pads(self, net: str) -> Iterator[tuple[list, list]]:
        return ((footprint, pad) for footprint, pad in self._all_pads() if _pad_net(pad, self._table) == net)

    def _all_pads(self) -> Iterator[tuple[list, list]]:
        for footprint in self._footprints:
            for pad in _children(footprint, "pad"):
                yield footprint, pad

    def _owns(self, item: list, net: str) -> bool:
        return kicad.routed_net(item, self._nets) == net

    def _pad(self, footprint: list, pad: list, net: str, kinds: tuple[str, ...] = ("smd", "thru_hole"), cut_corners: bool = True) -> Pad:
        if len(pad) < 4 or str(pad[2]) not in kinds or str(pad[3]) not in kicad.PAD_SHAPES:
            raise ValueError(f"unsupported {net} pad")
        through = str(pad[2]) == "thru_hole"
        if (any(_children(pad, name) for name in ("rect_delta", "primitives", "offset"))
                or bool(_children(pad, "drill")) != through):
            raise ValueError("unsupported pad geometry")
        if kicad.layer(footprint) != "F.Cu":
            raise ValueError("back-side footprint transform unsupported")
        center = kicad.pad_center(footprint, pad)
        kicad.pad_size(pad)
        layers = [name for name in kicad.only(pad, "layers")[1:] if isinstance(name, str) and name.endswith(".Cu")]
        if through and layers in (["*.Cu"], ["F.Cu", "B.Cu"]):
            layers = self.stack.names
        if any(name not in self.stack.layers for name in layers) or (len(layers) < 2 if through else len(layers) != 1):
            raise ValueError("unsupported pad layers")
        if _children(pad, "chamfer") and not cut_corners:
            raise ValueError("unsupported pad corners")
        return Pad((_reference(footprint), pad[1]), center, tuple(layers), kicad.pad_shape(pad, center),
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
        ends = kicad.only(item, "layers")[1:]
        layers = self.stack.layers
        if len(ends) != 2 or any(layer not in layers for layer in ends) or ends[0] == ends[1]:
            raise ValueError("invalid via layers")
        drill, size = number(kicad.only(item, "drill")[1]), number(kicad.only(item, "size")[1])
        if drill <= 0 or size <= drill + 2 * self.stack.via_plating_mm:
            raise ValueError("invalid via geometry")
        span = self.stack.between(*sorted((layers[ends[0]][0], layers[ends[1]][0])))
        return Via(kicad.coordinate(item, "at"), size, drill, tuple(span))


def _distinct(pads: Iterable[Pad]) -> dict[Pin, Pad]:
    pins = {}
    for pad in pads:
        if pad.pin in pins:
            raise ValueError("duplicate pad")
        pins[pad.pin] = pad
    return pins


def _around(footprint: list, pad: list) -> str:
    """Name of a pad whose outline is only known to lie within its area."""
    return "" if outlines.is_exact(pad) else ".".join(filter(None, (_reference(footprint), str(pad[1]))))


def _is_edge(item: object, prefix: str) -> bool:
    return (isinstance(item, list) and bool(item) and str(item[0]).startswith(prefix)
            and any("Edge.Cuts" in names[1:] for names in _children(item, "layer")))


def _read(design: dict, board: Path) -> tuple[list, bytes, list[dict]]:
    """The parsed board, its bytes and its parity warnings."""
    findings = board_parity(design, board)
    if any(finding.get("severity") != "warning" or finding.get("code") != UNLISTED_PADS for finding in findings):
        raise ValueError("board parity findings")
    data = board.read_bytes()
    root = sexpdata.loads(data.decode("utf-8"))
    # Ensure parity was evaluated against exactly the bytes used here.
    if board_parity(design, board) != findings or board.read_bytes() != data:
        raise ValueError("board changed during parity check")
    return root, data, findings
