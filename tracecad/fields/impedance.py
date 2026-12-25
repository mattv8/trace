"""Characteristic impedance of every straight track over its reference planes, from the cross-section formulas of PR 48."""

import math
from collections.abc import Iterator, Mapping

import numpy as np
from shapely.geometry import LineString

from tracecad.sim.parasitics.lines import CrossSection
from tracecad.sim.parasitics.stack import Stackup

from .board import Track
from .conduction import Copper

UNCERTAINTY_PCT = 5.0
_BROKEN_PCT = 20.0  # Where the plane is missing under a part of the track.
_LEAST_WIDTHS = 3.0  # Length of a track that is a line and not a joint.
_SAMPLES = 25
_WHOLE = 0.85  # Share of the track above copper that counts as all of it: holes beside its ends do no harm.


def impedances(copper: Copper) -> Iterator[dict]:
    """One value per track. Nets with a plane of their own are references, not lines."""
    references = {net for net, _ in copper.planes}
    known: dict[tuple, float | None] = {}
    for net in copper.board.nets.values():
        if net.name in references:
            continue
        for track in net.tracks:
            if track.line.length < _LEAST_WIDTHS * track.width:
                continue
            above, below, whole = _references(copper, track)
            if above is None and below is None:
                continue
            section = track.layer, track.width, above, below
            if section not in known:
                known[section] = _ohm(copper.board.stack, *section)
            if (ohm := known[section]) is None:
                continue
            start, end = track.line.coords
            yield {"net": net.name, "layer": track.layer, "from_mm": list(start), "to_mm": list(end), "width_mm": track.width,
                   "ohm": ohm, "source": "formula", "uncertainty_pct": UNCERTAINTY_PCT if whole else _BROKEN_PCT}


def nearest_reference(copper: Copper, piece: Mapping) -> tuple[str, float] | None:
    """The net of the nearest plane beside one of the pieces above, and the insulation between both in mm."""
    track, found = Track(LineString([piece["from_mm"], piece["to_mm"]]), piece["layer"], piece["width_mm"]), []
    for plane in _references(copper, track)[:2]:
        if plane is not None:
            (upper, thickness), (lower, _) = sorted((copper.board.stack.layers[plane], copper.board.stack.layers[track.layer]))
            sheet = copper.sheets[plane]
            under = sheet.label[tuple(copper.grid.locate(_along(track)).T)]
            found.append((lower - upper - thickness, sheet.nets[np.bincount(under[under > 0]).argmax() - 1]))
    if not found:
        return None
    gap, net = min(found)
    return net, gap


def _along(track: Track) -> np.ndarray:
    return np.array([track.line.interpolate(share, normalized=True).coords[0] for share in np.linspace(0.05, 0.95, _SAMPLES)])


def _references(copper: Copper, track: Track) -> tuple[str | None, str | None, bool]:
    """The nearest planes above and below that lie under most of a track, and whether they lie under all of it."""
    names = copper.board.stack.names
    cells = tuple(copper.grid.locate(_along(track)).T)
    index, found, whole = names.index(track.layer), [], True
    for others in (names[index - 1::-1] if index else [], names[index + 1:]):
        plane = None
        for name in others:
            covered = (copper.sheets[name].label[cells] > 0).mean() if name in copper.sheets else 0.0
            if covered > 0.5:
                plane, whole = name, whole and covered > _WHOLE
                break
        found.append(plane)
    return found[0], found[1], whole


def _ohm(stack: Stackup, layer: str, width: float, above: str | None, below: str | None) -> float | None:
    thickness = min(stack.layers[layer][1], width / 2)
    section = CrossSection(width, thickness, stack.side(layer, True, below), stack.side(layer, False, above))
    try:
        return math.sqrt(section.surface_inductance() / section.capacitance())
    except ValueError:
        return None
