"""Validate explicitly supplied copper before generating a native board."""

import hashlib
import json
from collections import Counter

import shapely
from shapely.geometry import LineString, Point, box
from shapely.strtree import STRtree

from .multilayer import (
    CLEARANCE_MM,
    EDGE_CLEARANCE_MM,
    LAYERS,
    POWER_WIDTH_MM,
    SIGNAL_WIDTH_MM,
    VIA_DRILL_MM,
    VIA_RADIUS_MM,
    _is_power,
    _pad_layers,
)
from .routing import HOLE_CLEARANCE_MM, pad_copper

MAX_CHECKS = 1_000_000
EPSILON = 1e-8


def fingerprint(pads, keepouts, width, height):
    """Bind routing to actual transformed pad envelopes and keepout regions."""
    return Fingerprints(pads, keepouts, width, height).current


def _geometry_stamp(shape):
    # Match KiCad's nanometre precision across native geometry libraries.
    snapped = shapely.set_precision(shape, 1e-6, mode="pointwise")
    return shapely.to_wkb(shapely.normalize(snapped), hex=True, byte_order=1)


def _drill_stamp(pad):
    if not (hole := pad.get("hole")):
        return {}
    stamp = {"hole": {"axis": _geometry_stamp(hole.axis),
                      "radius": round(hole.radius, 6), "plated": hole.plated}}
    if "copper_shape" in pad:
        copper = pad_copper(pad)
        stamp["copper_shape"] = _geometry_stamp(copper) if copper is not None else None
    return stamp


class Fingerprints:
    """Bind copper to board geometry, including when reading historical route stamps."""

    def __init__(self, pads, keepouts, width, height):
        self._identities = [(pad.get("ref"), pad.get("number")) for pad in pads]
        self._content = {
            "width": float(width), "height": float(height),
            "pads": [{"shape": _geometry_stamp(pad["shape"]), "center": [round(float(value), 6) for value in pad["center"]],
                      "net": "" if pad.get("no_connect", False) else pad["net"], "front": pad["front"],
                      "through": pad["through"], "stencil_only": pad.get("stencil_only", False)}
                     for pad in pads],
            "keepouts": [_geometry_stamp(region) for region in keepouts],
        }
        self._drills = [_drill_stamp(pad) for pad in pads]
        self.current = self.naming(())

    def naming(self, no_connects, *, legacy=False):
        """Fingerprint with the historical no-connect names, optionally without drill data."""
        listing = set(no_connects)
        pads = []
        for pad, (ref, number), drill in zip(self._content["pads"], self._identities, self._drills):
            net = pad["net"]
            if not net and ref is not None and (ref, number) in listing:
                net = f"unconnected-({ref}-Pad{number})"
            pads.append({**pad, "net": net, **({} if legacy else drill)})
        content = {**self._content, "pads": pads}
        return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":"),
                                         allow_nan=False).encode()).hexdigest()


    def after_earlier(self, stored, earlier_no_connects):
        """Restamp an earlier no-connect listing without changing its fingerprint format."""
        for listing in earlier_no_connects:
            if stored == self.naming(listing):
                return self.current
            if stored == self.naming(listing, legacy=True):
                return self.naming((), legacy=True)
        return None


def unlisted_as_no_connects(pads):
    """The same pads, each pad without a net on a net of its own, so that it blocks only the side it is on."""
    return [pad if pad["net"] else {**pad, "net": f"unconnected-(unlisted-{index})"} for index, pad in enumerate(pads)]


def validate(routing, pads, keepouts, width, height):
    """Check geometry and omitted nets. Native DRC must still prove connectivity."""
    nets = Counter(pad["net"] for pad in pads if pad["net"])
    traces, vias, copper = [], [], []
    try:
        for net, x1, y1, x2, y2, layer in routing["segments"]:
            if net not in nets or layer not in LAYERS or (layer == "In1.Cu" and net.upper() != "GND"):
                raise ValueError("segment has an unknown net or forbidden layer")
            if (x1, y1) == (x2, y2):
                raise ValueError("zero-length segment")
            thickness = POWER_WIDTH_MM if _is_power(net) else SIGNAL_WIDTH_MM
            shape = LineString([(x1, y1), (x2, y2)])
            traces.append((net, (x1, y1), (x2, y2), thickness, layer))
            copper.append((net, shape, thickness / 2, {LAYERS.index(layer)}, False))
        for net, x, y in routing["vias"]:
            if net not in nets:
                raise ValueError("via has an unknown net")
            vias.append((net, x, y))
            copper.append((net, Point(x, y), VIA_RADIUS_MM, set(range(4)), True))
        supplied = {item[0] for item in copper}
        # Through-hole pads can connect directly to the generated In1.Cu plane. DRC checks the fill.
        if "GND" in nets and all(pad["through"] for pad in pads if pad["net"] == "GND"):
            supplied.add("GND")
        for name, count in nets.items():
            if count > 1 and name not in supplied:
                raise ValueError(f"missing explicit copper for {name}")
        _check_geometry(copper, pads, keepouts, width, height)
    except ValueError as error:
        return [], [], [{"severity": "error", "code": "invalid_routing", "message": str(error)}]
    return traces, vias, []


def _check_geometry(copper, pads, keepouts, width, height):
    board = box(EDGE_CLEARANCE_MM, EDGE_CLEARANCE_MM,
                width - EDGE_CLEARANCE_MM, height - EDGE_CLEARANCE_MM)
    if width < 2 * EDGE_CLEARANCE_MM or height < 2 * EDGE_CLEARANCE_MM:
        raise ValueError("board is too small for edge clearance")
    holes = [(pad, pad["hole"]) for pad in pads if "hole" in pad]
    pads_end = len(copper) + len(pads)
    holes_start = pads_end + len(keepouts)
    shapes = ([item[1] for item in copper] + [pad_copper(pad) for pad in pads]
              + list(keepouts) + [hole.envelope for _, hole in holes])
    tree = STRtree(shapes)
    copper_count = len(copper)
    checks = 0
    for index, (net, shape, radius, layers, is_via) in enumerate(copper):
        if not board.buffer(-radius + EPSILON, join_style="mitre").covers(shape):
            raise ValueError("copper violates board edge clearance")
        min_x, min_y, max_x, max_y = shape.bounds
        margin = radius + max(VIA_RADIUS_MM + CLEARANCE_MM, HOLE_CLEARANCE_MM)
        candidates = tree.query(box(min_x - margin, min_y - margin, max_x + margin, max_y + margin))
        checks += len(candidates)
        if checks > MAX_CHECKS:
            raise ValueError("routing geometry exceeds validation budget")
        for candidate in candidates:
            if candidate >= holes_start:
                pad, hole = holes[candidate - holes_start]
                _check_hole((net, shape, radius, layers, is_via), pad, hole)
        for candidate in candidates:
            other = int(candidate)
            if other >= holes_start:
                continue
            if other < copper_count:
                if other <= index:
                    continue
                other_net, other_shape, other_radius, other_layers, other_via = copper[other]
                if net == other_net and not (is_via and other_via):
                    continue
                if not layers.intersection(other_layers):
                    continue
                distance = radius + other_radius + CLEARANCE_MM
            elif other < pads_end:
                pad = pads[other - copper_count]
                if is_via:
                    distance = radius + CLEARANCE_MM
                elif net == pad["net"] or not layers.intersection(_pad_layers(pad)):
                    continue
                else:
                    distance = radius + CLEARANCE_MM
                other_shape = shapes[other]
            else:
                other_shape = shapes[other]
                distance = radius + CLEARANCE_MM
            if shape.distance(other_shape) < distance - EPSILON:
                raise ValueError(f"{net} {shape.wkt} violates clearance to item {other} "
                                 f"at {other_shape.bounds} (requires {distance:g} mm)")


def _check_hole(copper, pad, hole):
    net, shape, radius, layers, is_via = copper
    copper_gap = hole.blocks(pad["net"], net)
    if not copper_gap and not is_via:
        return
    # Same-net plating waives copper clearance, not the separation of two drills.
    route_radius = radius if copper_gap else VIA_DRILL_MM / 2
    actual = shape.distance(hole.axis) - route_radius - hole.radius
    if actual < HOLE_CLEARANCE_MM - EPSILON:
        kind = "via" if is_via else f"segment on {LAYERS[next(iter(layers))]}"
        clearance = "hole clearance" if copper_gap else "drill-to-drill clearance"
        number = pad.get("number") or "unnumbered"
        raise ValueError(f"{net} {kind} {shape.wkt} violates {clearance} to {pad['ref']} pad {number} "
                         f"at {hole.axis.wkt}: {max(0, actual):.4f} mm actual, {HOLE_CLEARANCE_MM:.4f} mm required")
