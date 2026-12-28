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
    VIA_RADIUS_MM,
    _is_power,
    _pad_layers,
)

MAX_CHECKS = 1_000_000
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
    shapes = [item[1] for item in copper] + [pad["shape"] for pad in pads] + list(keepouts)
    tree = STRtree(shapes)
    copper_count, pad_count = len(copper), len(pads)
    checks = 0
    for index, (net, shape, radius, layers, is_via) in enumerate(copper):
        if not board.buffer(-radius + EPSILON, join_style="mitre").covers(shape):
            raise ValueError("copper violates board edge clearance")
        min_x, min_y, max_x, max_y = shape.bounds
        margin = radius + VIA_RADIUS_MM + CLEARANCE_MM
        candidates = tree.query(box(min_x - margin, min_y - margin, max_x + margin, max_y + margin))
        checks += len(candidates)
        if checks > MAX_CHECKS:
            raise ValueError("routing geometry exceeds validation budget")
        for candidate in candidates:
            other = int(candidate)
            if other < copper_count:
                if other <= index:
                    continue
                other_net, other_shape, other_radius, other_layers, other_via = copper[other]
                if net == other_net and not (is_via and other_via):
                    continue
                if not layers.intersection(other_layers):
                    continue
                distance = radius + other_radius + CLEARANCE_MM
            elif other < copper_count + pad_count:
                pad = pads[other - copper_count]
                if is_via:
                    distance = radius + CLEARANCE_MM
                elif net == pad["net"] or not layers.intersection(_pad_layers(pad)):
                    continue
                else:
                    distance = radius + CLEARANCE_MM
                other_shape = pad["shape"]
            else:
                other_shape = shapes[other]
                distance = radius + CLEARANCE_MM
            if shape.distance(other_shape) < distance - EPSILON:
                raise ValueError(f"{net} {shape.wkt} violates clearance to item {other} "
                                 f"at {other_shape.bounds} (requires {distance:g} mm)")
