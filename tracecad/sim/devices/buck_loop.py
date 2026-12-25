"""Loop gain of a regulator, from a bench that injects a voltage into its feedback path.

The injection source sits between the output and the top of the feedback divider, usually across a
resistor of about 10 ohm, as on a real board. With `net` on the divider side and `return_net` on
the output side the loop gain is minus the returned voltage over the injected one. The method needs
a low impedance on the output side and a high one towards the divider (R. D. Middlebrook,
"Measurement of loop gain in feedback systems", Int. J. Electronics 38(4), 1975).
"""

import cmath
import math
from collections.abc import Sequence
from itertools import pairwise
from typing import NamedTuple

from .. import service

_RETURNED, _INJECTED = "loop-returned", "loop-injected"


class Margins(NamedTuple):
    """Unity-gain frequency, phase margin there, and gain margin where the phase reaches -180 degrees."""

    crossover_hz: float
    phase_deg: float
    gain_db: float | None


class LoopGain(NamedTuple):
    frequency_hz: list[float]
    gain: list[complex]

    def margins(self) -> Margins:
        """Raise ValueError when the gain does not fall through one inside the swept range."""
        sizes, phases = [abs(value) for value in self.gain], _unwrapped(self.gain)
        places = [math.log(frequency) for frequency in self.frequency_hz]
        unity = _crossing(places, [math.log(size) for size in sizes])
        if unity is None:
            raise ValueError("CROSSOVER: the loop gain does not cross one in this sweep")
        reversal = _crossing(places, [phase + 180 for phase in phases])
        gain_db = None if reversal is None else -20 * math.log10(_at(places, sizes, reversal))
        return Margins(math.exp(unity), 180 + _at(places, phases, unity), gain_db)


def measure(design: dict, settings: dict, source: str) -> LoopGain:
    """Loop gain seen by this injection source of the selected bench.

    An AC bench gives the small-signal gain over its sweep. A transient bench with a sine source
    gives the gain at that frequency, averaged over the whole cycles at the end of the recording.
    """
    probed, bench = _with_probes(design, settings, source)
    solution = service.solve(probed, settings)
    traces = {trace["name"]: trace["values"] for trace in solution.wave["traces"]}
    if bench["analysis"] == "ac":
        returned, injected = ([cmath.rect(size, math.radians(angle)) for size, angle in zip(
            traces[name], traces[f"{name}-phase"], strict=True)] for name in (_RETURNED, _INJECTED))
        return LoopGain(solution.wave["x"], [-out / into for out, into in zip(returned, injected, strict=True)])
    frequency = next(item["frequency_hz"] for item in bench["sources"] if item["id"] == source)
    returned, injected = (_component(solution.wave["x"], traces[name], frequency) for name in (_RETURNED, _INJECTED))
    return LoopGain([frequency], [-returned / injected])


def _with_probes(design: dict, settings: dict, source: str) -> tuple[dict, dict]:
    spec = design["simulation_spec"]
    chosen = settings.get("bench", spec["testbenches"][0]["id"])
    bench = next((item for item in spec["testbenches"] if item["id"] == chosen), None)
    injection = next((item for item in (bench or {}).get("sources", []) if item["id"] == source), None)
    if injection is None or bench["analysis"] not in ("ac", "tran") or (
            bench["analysis"] == "tran" and injection["kind"] != "sine"):
        raise ValueError("INJECTION: name an AC source, or a sine source of a transient bench")
    kinds = ("voltage", "phase") if bench["analysis"] == "ac" else ("voltage",)
    probes = [{"id": name if kind == "voltage" else f"{name}-phase", "kind": kind, "net": net}
              for name, net in ((_RETURNED, injection.get("return_net")), (_INJECTED, injection["net"]))
              for kind in kinds]
    probed = {**bench, "probes": probes, "assertions": []}
    benches = [probed if item is bench else item for item in spec["testbenches"]]
    return {**design, "simulation_spec": {**spec, "testbenches": benches}}, bench


def _component(time: Sequence[float], values: Sequence[float], frequency: float) -> complex:
    """Fourier component at this frequency over the whole cycles that end the recording."""
    cycles = math.floor((time[-1] - time[0]) * frequency * (1 + 1e-9))
    if cycles < 1:
        raise ValueError("INJECTION: record at least one cycle of the injected sine")
    start = time[-1] - cycles / frequency
    kept = [(at, value) for at, value in zip(time, values, strict=True) if at >= start]
    mean = sum(value for _, value in kept) / len(kept)
    turns = [(at, (value - mean) * cmath.exp(-2j * math.pi * frequency * at)) for at, value in kept]
    return sum((right[0] - left[0]) * (left[1] + right[1]) for left, right in pairwise(turns))


def _unwrapped(gain: Sequence[complex]) -> list[float]:
    """Phase in degrees without jumps, starting between -270 and 90 degrees."""
    phases = [math.degrees(cmath.phase(gain[0]))]
    if phases[0] > 90:
        phases[0] -= 360
    for value in gain[1:]:
        phases.append(phases[-1] + (math.degrees(cmath.phase(value)) - phases[-1] + 180) % 360 - 180)
    return phases


def _crossing(places: Sequence[float], values: Sequence[float]) -> float | None:
    """Where the values first fall through zero, by linear interpolation."""
    for (left, before), (right, after) in pairwise(zip(places, values, strict=True)):
        if before >= 0 > after:
            return left + (right - left) * before / (before - after)
    return None


def _at(places: Sequence[float], values: Sequence[float], place: float) -> float:
    for (left, before), (right, after) in pairwise(zip(places, values, strict=True)):
        if left <= place <= right:
            return before + (after - before) * (place - left) / (right - left)
    raise ValueError("outside the sweep")
