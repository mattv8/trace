"""The places worth a look, ranked, as sentences with net, value, unit, place and moment."""

import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

import numpy as np
import shapely
from shapely.ops import nearest_points

from .board import Net, Pin
from .conduction import Copper
from .impedance import nearest_reference
from .solution import Peak, Solution

_MOST_PER_KIND = 5
_NOTABLE = 0.1  # Difference that explains another impedance, against the usual value.
_NEAR_MM = 3.0  # Beyond, a gap between nets is no matter for the board.
_LEAST_DROP_V = 1e-4
_LEAST_GAP_V = 0.05
_LEAST_TESLA = 1e-7
_STEADY = 0.02  # Change of a voltage below which its largest moment means nothing.
_MOSTLY = 0.5  # Share that resistance has to explain before a drop counts as resistive.
_ORDER = ("drop", "detour", "impedance", "gap", "density", "magnetic", "loss", "coupling")
_UNITS = {"V/mm": "V/mm", "A/mm2": "A/mm²"}
_SIDES = ("on the front", "on the back")


@dataclass(frozen=True)
class Voltages:
    """Volts of every net at its reference and of pads, at all samples."""

    reference: Mapping[str, Pin]
    nets: Mapping[str, np.ndarray]
    pads: Mapping[str, Mapping[Pin, np.ndarray]]
    resistive: Mapping[str, Mapping[Pin, np.ndarray]]


def ranked(solution: Solution, voltages: Voltages, impedance: Sequence[dict], magnetic: tuple[str, Peak, float] | None, axis_unit: str) -> list[dict]:
    """The strongest of every kind first, then the second of every kind, and so on."""
    kinds = {
        "drop": list(_drops(solution, voltages)), "density": list(_densities(solution)), "detour": list(_detours(solution)),
        "gap": list(_gaps(solution, voltages)), "loss": list(_losses(solution)), "impedance": list(_impedances(solution, impedance)),
        "magnetic": list(_magnetic(magnetic))}
    result = []
    for rank in range(_MOST_PER_KIND):
        for kind in _ORDER:
            if rank < len(kinds.get(kind, ())):
                place = kinds[kind][rank]
                sample = place.pop("sample")
                at = None if sample is None else float(solution.axis[sample])
                shown = _shown(place["value"], place["unit"])
                when = f" at {quantity(at, axis_unit)}" if at is not None and len(solution.axis) > 1 else ""
                detail = f" {place['detail'].removesuffix('.')}." if place["detail"] else ""
                result.append({"id": f"{kind}-{rank + 1}", "kind": kind, "other_net": None, "layer": None, "at": at, **place,
                               "text": f"{place['title']}: {shown}{when}.{detail}"})
    return result


def quantity(value: float, unit: str) -> str:
    """A number with three digits and a prefix, as in 203 mV."""
    if not value:
        return f"0 {unit}"
    powers = {-15: "f", -12: "p", -9: "n", -6: "µ", -3: "m", 0: "", 3: "k", 6: "M", 9: "G"}
    rounded = float(f"{value:.3g}")
    power = min(max(3 * math.floor(math.log10(abs(rounded)) / 3 + 1e-9), -15), 9)
    return f"{rounded / 10.0**power:.3g} {powers[power]}{unit}"


def _shown(value: float, unit: str) -> str:
    if unit in ("%", "V/mm", "A/mm2"):
        return f"{value:.3g} {_UNITS.get(unit, unit)}"
    return quantity(value, "Ω" if unit == "ohm" else unit)


def _pin(pin: Pin) -> str:
    return ".".join(pin)


def _layer(solution: Solution, layer: str) -> str:
    names = solution.copper.board.stack.names
    return _SIDES[0] if layer == names[0] else _SIDES[1] if layer == names[-1] else f"on {layer}"


def _end(net: Net, pin: Pin) -> dict:
    return {"ref": pin[0], "pad": pin[1], "at_mm": list(net.pads[pin].at)}


def _strongest(solution: Solution, values: np.ndarray) -> int:
    """The sample with the largest value among those that count."""
    return int(solution.covered[values[solution.covered].argmax()])


def _drops(solution: Solution, voltages: Voltages) -> Iterator[dict]:
    found = []
    for name, reference in voltages.reference.items():
        for pin, volts in voltages.pads[name].items():
            if pin == reference:
                continue
            drop = np.abs(volts - voltages.pads[name][reference])
            sample = _strongest(solution, drop)
            found.append((float(drop[sample]), sample, name, reference, pin))
    seen = set()
    for value, sample, name, reference, pin in sorted(found, reverse=True, key=lambda item: item[0]):
        if name in seen or value < _LEAST_DROP_V:
            continue
        seen.add(name)
        net = solution.copper.board.nets[name]
        steady = float(abs(voltages.resistive[name][pin][sample] - voltages.resistive[name][reference][sample]))
        detail = f"Mostly inductance: resistance alone gives {quantity(steady, 'V')}" if steady < _MOSTLY * value else ""
        yield {"net": name, "at_mm": list(net.pads[pin].at), "layer": net.pads[pin].layers[0], "value": value, "unit": "V", "sample": sample,
               "from": _end(net, reference), "to": _end(net, pin), "title": f"{name} from {_pin(reference)} to {_pin(pin)}", "detail": detail}


def _densities(solution: Solution) -> Iterator[dict]:
    for name, peak in sorted(solution.densities.items(), key=lambda item: -item[1].value):
        yield {"net": name, "at_mm": _at(peak), "layer": peak.layer, "value": peak.value, "unit": "A/mm2", "sample": peak.sample,
               "title": f"Current density of {name} {_layer(solution, peak.layer)}{_beside(solution, name, peak)}", "detail": ""}


def _losses(solution: Solution) -> Iterator[dict]:
    peaks = solution.densities
    for name, loss in sorted(solution.losses.items(), key=lambda item: -item[1][solution.covered].max()):
        sample = _strongest(solution, loss)
        if name in peaks and loss[sample] > 0:
            yield {"net": name, "at_mm": _at(peaks[name]), "layer": peaks[name].layer, "value": float(loss[sample]), "unit": "W",
                   "sample": sample, "title": f"Heat in the copper of {name}",
                   "detail": "All of the net together" + (", as the mean over a period" if solution.analysis == "ac" else "")}


def _detours(solution: Solution) -> Iterator[dict]:
    paths = solution.returns
    for name, path in sorted(paths.items(), key=lambda item: item[1].fast):
        yield {"net": name, "other_net": path.net, "at_mm": _at(path.worst), "layer": path.worst.layer, "value": 100 * path.fast,
               "unit": "%", "sample": None, "title": f"Return current of {name}",
               "detail": f"Within 1 mm of the trace at 10 MHz, {100 * path.steady:.0f} % once the current is steady. "
                         f"Least here, {100 * path.worst.value:.0f} %"}


def _gaps(solution: Solution, voltages: Voltages) -> Iterator[dict]:
    copper, found = solution.copper, []
    for layer in copper.board.stack.names:
        nets = [(net.name, shape) for net in copper.board.nets.values() if net.name in voltages.nets and (shape := copper_of(net, layer)) is not None]
        shapes = [shape for _, shape in nets]
        if len(shapes) < 2:
            continue
        shapely.prepare(shapes)
        one, other = shapely.STRtree(shapes).query(shapes, "dwithin", _NEAR_MM)
        for a, b in zip(one[one < other], other[one < other]):
            difference = np.abs(voltages.nets[nets[a][0]] - voltages.nets[nets[b][0]])
            sample = _strongest(solution, difference)
            if difference[sample] >= _LEAST_GAP_V:
                steady = np.ptp(difference[solution.covered]) < _STEADY * difference[sample]
                pair = sorted((nets[a], nets[b]), key=lambda net: -np.abs(voltages.nets[net[0]][solution.covered]).max())
                found.append((float(difference[sample]), None if steady else sample, layer, *pair))
    gaps = []
    for volts, sample, layer, (first, one), (second, other) in found:
        ends = [point.coords[0] for point in nearest_points(one, other)]
        distance = math.dist(*ends)
        if distance > 1e-3:
            gaps.append((volts / distance, volts, distance, sample, layer, first, second, ends))
    for stress, volts, distance, sample, layer, first, second, ends in sorted(gaps, key=lambda gap: -gap[0]):
        yield {"net": first, "other_net": second, "at_mm": [sum(axis) / 2 for axis in zip(*ends)], "layer": layer, "value": stress,
               "unit": "V/mm", "sample": sample, "from": {"ref": None, "pad": None, "at_mm": list(ends[0])},
               "to": {"ref": None, "pad": None, "at_mm": list(ends[1])}, "title": f"{first} to {second}, {layer}",
               "detail": f"{quantity(volts, 'V')} across {distance:.2f} mm"}


def copper_of(net: Net, layer: str) -> shapely.Geometry | None:
    """All copper of a net on a layer."""
    shapes = [track.area for track in net.tracks if track.layer == layer] + net.other.get(layer, [])
    shapes += [pad.shape for pad in net.pads.values() if layer in pad.layers] + ([net.fills[layer]] if layer in net.fills else [])
    return shapely.union_all(shapes) if shapes else None


def _impedances(solution: Solution, impedance: Sequence[dict]) -> Iterator[dict]:
    """Where a net's impedance departs most from the one that most of its length has."""
    by_net: dict[str, list[dict]] = {}
    for piece in impedance:
        by_net.setdefault(piece["net"], []).append(piece)
    found = []
    for pieces in by_net.values():
        lengths: dict[float, float] = {}
        for piece in pieces:
            lengths[piece["ohm"]] = lengths.get(piece["ohm"], 0.0) + math.dist(piece["from_mm"], piece["to_mm"])
        usual = max(lengths, key=lengths.get)
        worst = max(pieces, key=lambda piece: abs(math.log(piece["ohm"] / usual)))
        if abs(worst["ohm"] / usual - 1) > 0.1:
            common = next(piece for piece in pieces if piece["ohm"] == usual)
            found.append((abs(math.log(worst["ohm"] / usual)), worst, common))
    for _, worst, common in sorted(found, key=lambda item: -item[0]):
        middle = [(a + b) / 2 for a, b in zip(worst["from_mm"], worst["to_mm"])]
        yield {"net": worst["net"], "at_mm": middle, "layer": worst["layer"], "value": worst["ohm"], "unit": "ohm", "sample": None,
               "from": {"ref": None, "pad": None, "at_mm": list(worst["from_mm"])}, "to": {"ref": None, "pad": None, "at_mm": list(worst["to_mm"])},
               "title": f"{worst['net']} {_layer(solution, worst['layer'])}",
               "detail": f"{quantity(common['ohm'], 'Ω')} {_layer(solution, common['layer'])}{_reason(solution.copper, worst, common)}"}


def _reason(copper: Copper, here: dict, usual: dict) -> str:
    """Why the impedance of a piece differs from the usual one of its net, as the rest of a sentence about the usual one."""
    planes = nearest_reference(copper, here), nearest_reference(copper, usual)
    if None not in planes:
        (net, gap), (_, usual_gap) = planes
        if _differ(gap, usual_gap):
            plane = "ground" if net == copper.board.ground else "reference"
            return ". The {} plane is {} mm away here, not {} mm.".format(plane, *_apart(gap, usual_gap))
    if _differ(here["width_mm"], usual["width_mm"]):
        return ". The track is {} mm wide here, not {} mm.".format(*_apart(here["width_mm"], usual["width_mm"]))
    return ", where most of the net runs"


def _differ(value: float, usual: float) -> bool:
    return abs(value - usual) > _NOTABLE * usual


def _apart(one: float, other: float) -> tuple[str, str]:
    """Two different numbers with as many digits as it takes to tell them apart."""
    for digits in range(2, 6):
        texts = f"{one:.{digits}g}", f"{other:.{digits}g}"
        if texts[0] != texts[1]:
            break
    return texts


def _magnetic(found: tuple[str, Peak, float] | None) -> Iterator[dict]:
    """`found` names the net with the strongest current beside the peak, and the height above the board."""
    if found and found[1].value >= _LEAST_TESLA:
        net, peak, height = found
        yield {"net": net, "at_mm": _at(peak), "value": peak.value, "unit": "T", "sample": peak.sample,
               "title": "Magnetic field above the board", "detail": f"{height:g} mm above the top copper. Coils and part bodies are not included"}


def _at(peak: Peak) -> list[float]:
    return [float(value) for value in peak.at_mm]


def _beside(solution: Solution, name: str, peak: Peak) -> str:
    """The nearest pad of the net, within a few millimetres."""
    pads = solution.copper.board.nets[name].pads
    pin = min(pads, key=lambda pin: math.dist(pads[pin].at, peak.at_mm), default=None)
    return f" near {_pin(pin)}" if pin and math.dist(pads[pin].at, peak.at_mm) < _NEAR_MM else ""
