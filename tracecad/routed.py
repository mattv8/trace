"""Validate explicitly supplied copper before generating a native board."""

import hashlib
import json
import math
from collections import Counter
from dataclasses import dataclass
from itertools import chain
from typing import NamedTuple

import shapely
from shapely.geometry import LineString, Point, box
from shapely.ops import nearest_points
from shapely.strtree import STRtree

from .multilayer import (
    CLEARANCE_MM,
    EDGE_CLEARANCE_MM,
    LAYERS,
    POWER_WIDTH_MM,
    SIGNAL_WIDTH_MM,
    VIA_RADIUS_MM,
    _is_power,
    _pad_layers,
)

MAX_CHECKS = 1_000_000
MAX_REPORTED = 50
EPSILON = 1e-8


def fingerprint(pads, keepouts, width, height):
    """Bind routing to actual transformed pad envelopes and keepout regions."""
    return Fingerprints(pads, keepouts, width, height).current


class Fingerprints:
    """Fingerprints of one board's pads and keepouts. They differ only in which unused pads carry a no-connect name."""

    def __init__(self, pads, keepouts, width, height):
        def geometry(shape):
            # Match KiCad's nanometre precision across native geometry libraries.
            snapped = shapely.set_precision(shape, 1e-6, mode="pointwise")
            return shapely.to_wkb(shapely.normalize(snapped), hex=True, byte_order=1)

        self._identities = [(pad.get("ref"), pad.get("number")) for pad in pads]
        self._content = {
            "width": float(width), "height": float(height),
            "pads": [{"shape": geometry(pad["shape"]), "center": [round(float(value), 6) for value in pad["center"]],
                      "net": "" if pad.get("no_connect", False) else pad["net"], "front": pad["front"],
                      "through": pad["through"], "stencil_only": pad.get("stencil_only", False)}
                     for pad in pads],
            "keepouts": [geometry(region) for region in keepouts],
        }
        self.current = self.naming(())

    def naming(self, no_connects):
        """The fingerprint as stamped while the unused pads in no_connects, given as (ref, number), carried their KiCad name."""
        listing = set(no_connects)
        pads = []
        for pad, (ref, number) in zip(self._content["pads"], self._identities):
            net = pad["net"]
            if not net and ref is not None and (ref, number) in listing:
                net = f"unconnected-({ref}-Pad{number})"
            pads.append({**pad, "net": net})
        content = {**self._content, "pads": pads}
        return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode()).hexdigest()


def unlisted_as_no_connects(pads):
    """The same pads, each pad without a net on a net of its own, so that it blocks only the side it is on."""
    return [pad if pad["net"] else {**pad, "net": f"unconnected-(unlisted-{index})"} for index, pad in enumerate(pads)]


def validate(routing, pads, keepouts, width, height):
    """Check geometry and omitted nets. Native DRC must still prove connectivity."""
    nets = Counter(pad["net"] for pad in pads if pad["net"])
    traces, vias, copper, unreadable = _read(routing, nets)
    findings = _reported(chain(unreadable, _missing(nets, pads, copper),
                               _too_close(copper, pads, keepouts, width, height)))
    return ([], [], findings) if findings else (traces, vias, [])


def _finding(text):
    return {"severity": "error", "code": "invalid_routing", "message": text}


class _Unreadable(NamedTuple):
    template: str
    args: tuple = ()

    def finding(self):
        return _finding(self.template.format(*self.args))


class _Missing(NamedTuple):
    nets: list[str]

    def finding(self):
        names = f"net {self.nets[0]}" if len(self.nets) == 1 else f"{len(self.nets)} nets: {', '.join(self.nets)}"
        return _finding(f"No copper for {names}. "
                        "Every net with two or more pads needs segments or vias, unchanged nets included.")


class _Piece(NamedTuple):
    net: str
    shape: object
    radius: float
    layers: set[int]
    is_via: bool

    def name(self, net):
        return _via_name(self) if self.is_via else _track_name(self)

    def own_via_clearance(self, net):
        return self.is_via and self.net == net

    def other_width(self, piece):
        if not self.is_via and self.net != piece.net and self.radius != piece.radius:
            return f" and {self.net} tracks {_number(self.radius * 2)} mm"
        return ""


class _Obstacle:
    def own_via_clearance(self, net):
        return False

    def other_width(self, piece):
        return ""


@dataclass(frozen=True)
class _Pad(_Obstacle):
    pad: dict

    @property
    def shape(self):
        return self.pad["shape"]

    def name(self, net):
        return _pad_name(self.pad, net)

    def own_via_clearance(self, net):
        return self.pad["net"] == net


@dataclass(frozen=True)
class _Keepout(_Obstacle):
    shape: object

    def name(self, net):
        return _keepout_name(self.shape)


@dataclass(frozen=True)
class _Edge(_Obstacle):
    outside: bool

    def name(self, net):
        return "board edge"


class _TooClose(NamedTuple):
    piece: _Piece
    other: object
    at: object
    gap: float
    required: float

    def finding(self):
        piece, other = self.piece, self.other
        point = self.at if self.at is not None else nearest_points(piece.shape, other.shape)[0]
        layer = LAYERS[next(iter(piece.layers))] if not piece.is_via else None
        against = other.name(piece.net)
        gap = max(0, math.floor(self.gap * 10000 + 1e-6) / 10000)
        subject = f"{piece.net} {'via' if piece.is_via else f'track on {layer}'} at {_point(point)}"
        target = "the board edge" if isinstance(other, _Edge) else against
        if isinstance(other, _Edge) and other.outside:
            verb = "lies" if piece.is_via else "runs"
            text = f"{subject} {verb} outside the board; copper keeps {_number(self.required)} mm from its edge."
        else:
            relation = f"touches {target}" if gap == 0 else f"is {_number(gap)} mm from {target}"
            text = f"{subject} {relation}; {_number(self.required)} mm is required."
        if piece.is_via and other.own_via_clearance(piece.net):
            text += " Vias keep this distance from every pad and via, also of their own net."
        if not piece.is_via and not isinstance(other, _Edge):
            text += f" Trace draws {piece.net} tracks {_number(piece.radius * 2)} mm{other.other_width(piece)} wide."
        finding = _finding(text) | {"net": piece.net, "at": [round(point.x, 4), round(point.y, 4)],
                                    "gap_mm": gap, "clearance_mm": self.required, "against": against}
        if layer:
            finding["layer"] = layer
        return finding


class _BudgetExhausted(Exception):
    pass


def _reported(problems):
    findings, omitted = [], 0
    try:
        for problem in problems:
            if len(findings) < MAX_REPORTED:
                findings.append(problem.finding())
            else:
                omitted += 1
    except _BudgetExhausted:
        findings.append(_finding(f"The copper is too dense to check completely; the check stopped after {MAX_CHECKS} comparisons."))
    if omitted:
        description = "problem is" if omitted == 1 else "problems are"
        findings.append(_finding(f"{omitted} more {description} not listed."))
    return findings


def _read(routing, nets):
    traces, vias, copper, unreadable = [], [], [], []
    for index, (net, x1, y1, x2, y2, layer) in enumerate(routing["segments"]):
        if net not in nets:
            error = _Unreadable("Segment {} names the net {}, which no pad is on.", (index, net))
        elif layer not in LAYERS:
            error = _Unreadable("Segment {} is on unknown layer {}.", (index, layer))
        elif layer == "In1.Cu" and net.upper() != "GND":
            error = _Unreadable("Segment {} is on In1.Cu, the GND plane; only GND copper may be drawn there.", (index,))
        elif (x1, y1) == (x2, y2):
            error = _Unreadable("Segment {} of net {} has no length.", (index, net))
        else:
            thickness = POWER_WIDTH_MM if _is_power(net) else SIGNAL_WIDTH_MM
            shape = LineString([(x1, y1), (x2, y2)])
            traces.append((net, (x1, y1), (x2, y2), thickness, layer))
            copper.append(_Piece(net, shape, thickness / 2, {LAYERS.index(layer)}, False))
            continue
        unreadable.append(error)
    for index, (net, x, y) in enumerate(routing["vias"]):
        if net not in nets:
            unreadable.append(_Unreadable("Via {} names the net {}, which no pad is on.", (index, net)))
            continue
        vias.append((net, x, y))
        copper.append(_Piece(net, Point(x, y), VIA_RADIUS_MM, set(range(4)), True))
    return traces, vias, copper, unreadable


def _missing(nets, pads, copper):
    supplied = {piece.net for piece in copper}
    # Through-hole pads can connect directly to the generated In1.Cu plane. DRC checks the fill.
    if "GND" in nets and all(pad["through"] for pad in pads if pad["net"] == "GND"):
        supplied.add("GND")
    missing = sorted(name for name, count in nets.items() if count > 1 and name not in supplied)
    if missing:
        yield _Missing(missing)


def _too_close(copper, pads, keepouts, width, height):
    board = box(EDGE_CLEARANCE_MM, EDGE_CLEARANCE_MM,
                width - EDGE_CLEARANCE_MM, height - EDGE_CLEARANCE_MM)
    if width < 2 * EDGE_CLEARANCE_MM or height < 2 * EDGE_CLEARANCE_MM:
        yield _Unreadable("Board is too small for edge clearance.")
        return
    shapes = [piece.shape for piece in copper] + [pad["shape"] for pad in pads] + list(keepouts)
    tree = STRtree(shapes)
    copper_count, pad_count = len(copper), len(pads)
    checks = 0
    for index, (net, shape, radius, layers, is_via) in enumerate(copper):
        if not board.buffer(-radius + EPSILON, join_style="mitre").covers(shape):
            endpoints = [Point(point) for point in shape.coords]
            point = min(endpoints, key=lambda p: min(p.x, p.y, width - p.x, height - p.y))
            gap = min(point.x, point.y, width - point.x, height - point.y) - radius
            outside = not (0 <= point.x <= width and 0 <= point.y <= height)
            yield _TooClose(copper[index], _Edge(outside), point, gap, EDGE_CLEARANCE_MM)
        min_x, min_y, max_x, max_y = shape.bounds
        margin = radius + VIA_RADIUS_MM + CLEARANCE_MM
        candidates = tree.query(box(min_x - margin, min_y - margin, max_x + margin, max_y + margin))
        checks += len(candidates)
        if checks > MAX_CHECKS:
            raise _BudgetExhausted
        for candidate in candidates:
            other = int(candidate)
            if other < copper_count:
                if other <= index:
                    continue
                obj = copper[other]
                other_net, other_shape, other_radius, other_layers, other_via = obj
                if net == other_net and not (is_via and other_via):
                    continue
                if not layers.intersection(other_layers):
                    continue
                distance = radius + other_radius + CLEARANCE_MM
            elif other < copper_count + pad_count:
                pad = pads[other - copper_count]
                obj = _Pad(pad)
                other_radius = 0
                if is_via:
                    distance = radius + CLEARANCE_MM
                elif net == pad["net"] or not layers.intersection(_pad_layers(pad)):
                    continue
                else:
                    distance = radius + CLEARANCE_MM
                other_shape = pad["shape"]
            else:
                other_shape = shapes[other]
                obj = _Keepout(other_shape)
                other_radius = 0
                distance = radius + CLEARANCE_MM
            measured = shape.distance(other_shape)
            if measured < distance - EPSILON:
                yield _TooClose(copper[index], obj, None, measured - radius - other_radius, CLEARANCE_MM)


def _number(value):
    result = f"{value:.4f}".rstrip("0").rstrip(".")
    return "0" if result in ("", "-0") else result


def _point(point):
    return f"({_number(point.x)}, {_number(point.y)})"


def _track_name(piece):
    return f"the {piece.net} track on {LAYERS[next(iter(piece.layers))]}"


def _via_name(piece):
    return f"the {piece.net} via at {_point(piece.shape)}"


def _pad_name(pad, net):
    ref, number = pad.get("ref"), pad.get("number")
    if ref and not number:
        return _opening_name(pad, ref)
    name = f"pad {ref}.{number}" if ref and number else "a pad"
    if pad.get("no_connect"):
        return f"{name} (not connected)"
    if not pad["net"]:
        return f"{name}, which the design does not list and which therefore blocks every layer"
    if pad["net"] == net:
        return f"{name} of its own net"
    return f"{name} ({pad['net']})"


def _opening_name(pad, ref):
    return f"a {'paste opening' if pad.get('stencil_only') else 'hole'} of {ref}"


def _keepout_name(shape):
    x1, y1, x2, y2 = shape.bounds
    return f"a keepout from {_point(Point(x1, y1))} to {_point(Point(x2, y2))}"
