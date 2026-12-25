"""Small circuits around a two-input power multiplexer, and measurements on their native solver samples."""

from bisect import bisect_left
from itertools import groupby

from tracecad.sim.models import inspect
from tracecad.sim.service import solve

ON_RESISTANCE = 0.04  # Typical TPS2116 at 3.3 V, SLVSFG1A section 6.5.
STIFF_OHM = 1e-3  # Source resistance unless a test declares another.
_NETS = {"gnd": "GND", "out": "RAIL", "out1": "RAIL", "out2": "RAIL",
         "in1": "MAIN", "in2": "AUX", "pr1": "SELECT", "mode": "MODE"}
_PASSIVES = {"R": "resistor", "C": "capacitor"}
_CONDUCTING_A = 1e-6
_REVERSAL_S = 1e-7  # A current that changes its direction is close to zero for less than this. A real gap lasts for the whole delay.
PROBES = [{"id": "rail", "kind": "voltage", "net": "RAIL"},
          {"id": "main", "kind": "voltage", "net": "MAIN"},
          {"id": "aux", "kind": "voltage", "net": "AUX"},
          {"id": "main-current", "kind": "device_current", "ref": "U1", "observable": "primary"},
          {"id": "aux-current", "kind": "device_current", "ref": "U1", "observable": "secondary"}]


def multiplexer(model: str = "tps2116", **binding) -> dict:
    """A binding of the multiplexer. Pads without a package follow the terminal order."""
    manifest = inspect(model)
    pads = manifest["pin_map"] or {name: str(pad) for pad, name in enumerate(manifest["terminals"], 1)}
    return {"model": model, "pin_map": pads, **binding}


def circuit(bench: dict, parts=(), mux: dict | None = None, **nets: str) -> dict:
    """MAIN and AUX feed RAIL through U1. Each further part is (reference, value, net, net)."""
    assert nets.keys() <= _NETS.keys(), "nets are named by the terminal they connect to"
    mux = mux or multiplexer()
    package = {key: value for key, value in inspect(mux["model"]).items() if key in ("mpn", "footprint") and value}
    components = [{"ref": "U1", **package,
                   "pins": {pad: (_NETS | nets)[terminal] for terminal, pad in mux["pin_map"].items()}}]
    components += [{"ref": ref, "value": value, "pins": {"1": first, "2": second}} for ref, value, first, second in parts]
    bindings = {"U1": mux, **{ref: {"model": _PASSIVES[ref[0]], "pin_map": {"p": "1", "n": "2"}} for ref, *_ in parts}}
    return {"name": "power-mux", "components": components, "simulation_spec": {
        "version": 1, "ground": "GND", "bindings": bindings,
        "testbenches": [{"id": "bench", "analysis": "tran", "probes": PROBES, **bench}]}}


def dc(net: str, volts: float, ohms: float = STIFF_OHM, **changes) -> dict:
    return {"id": net.lower(), "net": net, "kind": "dc", "value": volts, "resistance_ohm": ohms, **changes}


def pwl(net: str, *points: tuple[float, float], ohms: float = STIFF_OHM) -> dict:
    return {"id": net.lower(), "net": net, "kind": "pwl", "value": points[0][1], "resistance_ohm": ohms,
            "points": [list(point) for point in points]}


def drawing(amperes: float) -> dict:
    return {"id": "load", "net": "RAIL", "current": {"kind": "dc", "value": amperes, "knee_v": 0.5}}


def resistive(ohms: float) -> dict:
    return {"id": "load", "net": "RAIL", "resistance_ohm": ohms}


class Waves:
    """Every solver sample of a circuit with one multiplexer."""

    def __init__(self, times: list[float], traces: dict[str, list[float]]):
        self.times = times
        self._traces = traces

    def __getitem__(self, name: str) -> list[float]:
        return self._traces[name]

    def __len__(self) -> int:
        return len(self.times)

    def at(self, name: str, moment: float) -> float:
        values = self[name]
        index = min(max(bisect_left(self.times, moment), 1), len(self) - 1)
        fraction = (moment - self.times[index - 1]) / (self.times[index] - self.times[index - 1])
        return values[index - 1] + fraction * (values[index] - values[index - 1])

    def lowest(self, name: str, start: float = 0.0) -> float:
        return min(value for time, value in zip(self.times, self[name], strict=True) if time >= start)

    def crossing(self, name: str, level: float, start: float = 0.0) -> float:
        """The interpolated time at which a trace first passes a level, in either direction."""
        values = self[name]
        index = next(i for i in range(1, len(self))
                     if self.times[i] > start and (values[i - 1] < level) != (values[i] < level))
        fraction = (level - values[index - 1]) / (values[index] - values[index - 1])
        return self.times[index - 1] + fraction * (self.times[index] - self.times[index - 1])

    def supplies(self, start: float = 0.0) -> list[tuple[str, float, float]]:
        """What feeds the rail from start on, as (inputs, first sample, last sample). An empty name means neither.

        A current that passes through zero does not interrupt its supply.
        """
        def feeding(sample):
            _, main, aux = sample
            return " and ".join(name for name, current in (("main", main), ("aux", aux)) if abs(current) > _CONDUCTING_A)

        samples = zip(self.times, self["main-current"], self["aux-current"], strict=True)
        spans = []
        for name, group in groupby(samples, feeding):
            times = [time for time, *_ in group]
            reversal = len(spans) > 1 and not spans[-1][0] and spans[-2][0] == name and times[0] - spans[-2][2] < _REVERSAL_S
            if reversal:
                del spans[-1]
                spans[-1] = (name, spans[-1][1], times[-1])
            else:
                spans.append((name, times[0], times[-1]))
        return [span for span in spans if span[2] >= start]

    def order(self, start: float = 0.0) -> list[str]:
        return [name for name, *_ in self.supplies(start)]

    def unpowered(self, start: float = 0.0) -> list[float]:
        """The length of every gap, from the last sample with a supply to the next one with a supply."""
        spans = self.supplies(start)
        before = [spans[0][1], *(end for _, _, end in spans)]
        after = [*(begin for _, begin, _ in spans[1:]), spans[-1][2]]
        return [after[index] - before[index] for index, (name, *_) in enumerate(spans) if not name]


def simulate(design: dict, **settings: str) -> Waves:
    wave = solve(design, settings).wave
    return Waves(wave["x"], {trace["name"]: trace["values"] for trace in wave["traces"]})
