"""Random step-down converters, and what physics and docs/buck-model.md say about them.

Written from the guide and the declared parameters alone, by someone who has not read the models. A closed form here
that disagrees with a model is a contradiction between the model and its guide, or an error in this file.
"""

import math
import random
from bisect import bisect_left
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from itertools import accumulate, pairwise

from tracecad.sim.service import solve

AVERAGED, SWITCHING = "buck_averaged", "buck_switching"
SOURCE_OHM = 1e-3
FILTER_S = 1e-6  # The comparators of the supply and the enable see their pins through this time constant.
DIVIDER_BOTTOM_OHM = 10e3
RINGING_S = 50e-12
_TERMINALS = {"vin": ("1", "BUS"), "gnd": ("2", "GND"), "en": ("3", "ENABLE"), "fb": ("4", "SENSE"), "sw": ("5", "PHASE")}
PROBES = [
    {"id": "input-voltage", "kind": "voltage", "net": "BUS"},
    {"id": "output", "kind": "voltage", "net": "RAIL"},
    {"id": "feedback", "kind": "voltage", "net": "SENSE"},
    {"id": "phase", "kind": "voltage", "net": "PHASE"},
    {"id": "coil", "kind": "device_current", "ref": "U1", "observable": "inductor"},
    {"id": "input", "kind": "device_current", "ref": "U1", "observable": "input"},
]


@dataclass(frozen=True)
class Converter:
    """One design: the controller's parameters and the parts around it, in SI units."""

    controller: dict[str, float]
    input_v: float
    rated_a: float
    inductance: float
    coil_ohm: float
    output_f: float
    output_ohm: float
    divider_ratio: float
    crossover: float

    def __getattr__(self, name: str) -> float:
        try:
            return self.controller[name]
        except KeyError as error:
            raise AttributeError(name) from error

    @property
    def period(self) -> float:
        return 1 / self.switching_frequency

    @property
    def nominal_v(self) -> float:
        return self.reference * self.divider_ratio

    @property
    def divider_a(self) -> float:
        return self.nominal_v / (DIVIDER_BOTTOM_OHM * self.divider_ratio)

    def with_controller(self, **changes: float) -> "Converter":
        return replace(self, controller=self.controller | changes)

    @property
    def diode_time(self) -> float:
        """Per period: both dead times, and the time in which the high side takes the current over from the diode."""
        return 2 * self.dead_time + self.overlap_time

    def duty(self, input_v: float, output_v: float, coil_a: float, period: float) -> float:
        """The volt-second balance of the coil in continuous conduction."""
        diode = self.diode_time / period
        needed = output_v + coil_a * self.coil_ohm + (1 - diode) * coil_a * self.low_resistance + diode * self.diode_voltage
        return needed / (input_v - coil_a * (self.high_resistance - self.low_resistance))

    def losses(self, input_v: float, coil_a: float, ripple_a: float, duty: float) -> float:
        """The sum of the losses that the guide declares, at the clock frequency."""
        square = coil_a**2 + ripple_a**2 / 12
        diode = self.diode_time / self.period
        conduction = self.coil_ohm + duty * self.high_resistance + (1 - duty - diode) * self.low_resistance
        per_pulse = input_v * coil_a * self.overlap_time + (self.switch_capacitance * input_v + self.gate_charge) * input_v
        return square * conduction + diode * self.diode_voltage * coil_a + per_pulse / self.period + self.quiescent * input_v

    def regulated(self, input_v: float, coil_a: float) -> "Operation":
        """Continuous conduction at the clock frequency. The finite gain of the amplifier leaves the only error."""
        output_v = self.nominal_v
        for _ in range(20):
            duty = self.duty(input_v, output_v, coil_a, self.period)
            ripple = (input_v - output_v - coil_a * (self.high_resistance + self.coil_ohm)) / self.inductance * duty * self.period
            command = coil_a + ripple / 2 + self.slope_compensation * duty * self.period
            gain = self.current_gain * self.amplifier_gm * self.amplifier_resistance
            output_v = self.divider_ratio * (self.reference - command / gain)
        input_a = (output_v * coil_a + self.losses(input_v, coil_a, ripple, duty)) / input_v
        return Operation(output_v, input_a, coil_a + ripple / 2)

    def dropped_out_v(self, input_v: float, coil_a: float) -> float:
        """The output when the longest high time and the shortest low time make up a period."""
        period = self.maximum_on + self.minimum_off
        high, diode = self.maximum_on / period, self.diode_time / period
        low_drop = (1 - high - diode) * coil_a * self.low_resistance + diode * self.diode_voltage
        return high * (input_v - coil_a * self.high_resistance) - low_drop - coil_a * self.coil_ohm

    def limited_a(self, input_v: float, output_v: float, shortest_s: float = 0.0) -> float:
        """The coil's average current in an overload that holds the output at output_v.

        A pulse ends at the peak limit less the slope compensation, but not before shortest_s, and the next one waits for
        the valley limit. A real part's limit falls with the duty cycle too (TI LMR36506, SNVSBB6C, section 7.3.8).
        """
        coil_a = self.valley_limit
        for _ in range(50):
            rise = (input_v - output_v - coil_a * (self.high_resistance + self.coil_ohm)) / self.inductance
            on_time = self.duty(input_v, output_v, coil_a, self.period) * self.period
            if self.peak_limit - (self.slope_compensation + rise) * on_time > self.valley_limit:
                on_time = (self.peak_limit - self.valley_limit) / (self.slope_compensation + rise)
            coil_a = self.peak_limit - (self.slope_compensation + rise / 2) * on_time
            if on_time < shortest_s:
                coil_a = max(self.peak_limit - (self.slope_compensation + rise / 2) * shortest_s, self.valley_limit + rise * shortest_s / 2)
        return coil_a

    @property
    def reverse_limit_a(self) -> float:
        """The largest reverse current with forced PWM: there the low side turns off until the next period."""
        return self.peak_limit / 2

    @property
    def full_duty_a(self) -> float:
        """What the slope compensation leaves of the peak limit when a pulse lasts a whole clock period or longer."""
        return self.peak_limit - self.slope_compensation * self.period

    @property
    def pin_f(self) -> float:
        """The capacitance at the switch pin of the averaged form: it gives the current control its delay of half a period."""
        return 1 / (self.inductance * (math.pi * self.switching_frequency) ** 2)

    @property
    def skipping_below_a(self) -> float:
        """The coil's average current with pulses of the smallest peak at the full clock rate."""
        times = 1 / (self.input_v - self.nominal_v) + 1 / self.nominal_v
        return self.minimum_peak**2 * self.inductance * times / 2 / self.period


def trip_time(high_v: float, low_v: float, threshold_v: float) -> float:
    """How long a pin has to fall from one level to another before the comparator's filter reaches the threshold."""
    return FILTER_S * math.log((high_v - low_v) / (threshold_v - low_v))


@dataclass(frozen=True)
class Operation:
    output_v: float
    input_a: float
    peak_a: float


def _log_uniform(rng: random.Random, low: float, high: float) -> float:
    return math.exp(rng.uniform(math.log(low), math.log(high)))


def random_converter(seed: int) -> Converter:
    """A converter that a careful designer could have built: stable, and with room to every limit at its rated load."""
    rng = random.Random(seed)
    frequency = _log_uniform(rng, 250e3, 1.5e6)
    period = 1 / frequency
    reference, output_v, duty = rng.uniform(0.6, 1.2), _log_uniform(rng, 1.3, 12), rng.uniform(0.15, 0.75)
    input_v, rated = output_v / duty, _log_uniform(rng, 0.4, 8)
    ripple = rated * rng.uniform(0.2, 0.4)
    inductance = output_v * (1 - duty) * period / ripple
    drop_ohm = output_v / rated  # The load's resistance; the parts in the current path are small against it.
    crossover = frequency / rng.uniform(12, 25)
    output_f = 0.5 * rated / (2 * math.pi * crossover * 0.03 * output_v) * rng.uniform(0.8, 2)
    slope = rng.uniform(0.55, 1) * output_v / inductance  # Half the fall of the current avoids subharmonics at any duty.
    peak_limit = (rated + ripple / 2 + slope * duty * period) * rng.uniform(1.3, 2)
    current_gain = peak_limit / rng.uniform(0.4, 0.9)
    transconductance = _log_uniform(rng, 100e-6, 1e-3)
    compensation = 2 * math.pi * crossover * output_f * (output_v / reference) / (transconductance * current_gain)
    smallest_peak = ripple * rng.uniform(0.3, 0.9)
    soft_start = max(rng.uniform(0.5e-3, 3e-3), 40 / crossover, output_f * output_v / (0.2 * rated))
    uvlo = input_v * rng.uniform(0.45, 0.75)
    enable = rng.uniform(1.0, 1.5)
    controller = {
        "switching_frequency": frequency,
        "reference": reference,
        "amplifier_gm": transconductance,
        "amplifier_resistance": _log_uniform(rng, 500, 5000) / transconductance,
        "compensation_resistance": compensation,
        "compensation_capacitance": rng.uniform(4, 10) / (2 * math.pi * crossover * compensation),
        "compensation_hf_capacitance": 1 / (2 * math.pi * frequency * rng.uniform(0.5, 1) * compensation),
        "current_gain": current_gain,
        "slope_compensation": slope,
        "peak_limit": peak_limit,
        "valley_limit": rated + (peak_limit - rated) * rng.uniform(0.3, 0.9),
        "minimum_peak": smallest_peak,
        "zero_cross": smallest_peak * rng.uniform(0.02, 0.1),
        "light_load_rise": rng.uniform(0.002, 0.01),
        "high_resistance": drop_ohm * rng.uniform(0.005, 0.03),
        "low_resistance": drop_ohm * rng.uniform(0.005, 0.03),
        "diode_voltage": rng.uniform(0.4, 0.8),
        "dead_time": period * rng.uniform(0.004, 0.012),
        "minimum_on": period * duty * rng.uniform(0.2, 0.5),
        "minimum_off": period * (1 - duty) * rng.uniform(0.2, 0.5),
        "maximum_on": period * rng.uniform(3, 10),
        "soft_start": soft_start,
        "uvlo_rising": uvlo,
        "uvlo_falling": uvlo * rng.uniform(0.8, 0.95),
        "enable_rising": enable,
        "enable_falling": enable * rng.uniform(0.8, 0.95),
        "quiescent": _log_uniform(rng, 50e-6, 1e-3),
        "shutdown": _log_uniform(rng, 1e-6, 10e-6),
        "overlap_time": period * rng.uniform(0.003, 0.01),
        "switch_capacitance": 0.001 * rated * period / input_v * rng.uniform(0.5, 2),
        "gate_charge": 0.001 * rated * period * rng.uniform(0.5, 2),
    }
    return Converter(controller, input_v, rated, inductance, drop_ohm * rng.uniform(0.005, 0.02), output_f,
                     rng.uniform(0.02, 0.2) / (2 * math.pi * crossover * output_f), output_v / reference, crossover)


def design(converter: Converter, bench: dict, model: str = AVERAGED, parts: tuple = ()) -> dict:
    """The converter on a bench. Each further part is (reference, model, value, net, net)."""
    around = [("L1", "inductor", converter.inductance, "PHASE", "RAIL"), ("C1", "capacitor", converter.output_f, "RAIL", "GND"),
              ("R1", "resistor", DIVIDER_BOTTOM_OHM * (converter.divider_ratio - 1), "RAIL", "SENSE"),
              ("R2", "resistor", DIVIDER_BOTTOM_OHM, "SENSE", "GND"), *parts]
    components = [{"ref": "U1", "pins": dict(_TERMINALS.values())}]
    components += [{"ref": ref, "value": f"{value:.12g}", "pins": {"1": first, "2": second}} for ref, _, value, first, second in around]
    bindings = {"U1": {"model": model, "pin_map": {name: pad for name, (pad, _) in _TERMINALS.items()}, "parameters": converter.controller}}
    bindings |= {ref: {"model": kind, "pin_map": {"p": "1", "n": "2"}} for ref, kind, *_ in around}
    corner = {"id": "nominal", "variations": {"L1": {"esr_ohm": converter.coil_ohm}, "C1": {"esr_ohm": converter.output_ohm}}}
    return {"name": "campaign", "components": components, "simulation_spec": {
        "version": 1, "ground": "GND", "bindings": bindings,
        "testbenches": [{"id": "bench", "analysis": "tran", "probes": PROBES, "corners": [corner], **bench}]}}


def dc(net: str, volts: float, ohms: float = SOURCE_OHM) -> dict:
    return {"id": net.lower(), "net": net, "kind": "dc", "value": volts, "resistance_ohm": ohms}


def pwl(net: str, *points: tuple[float, float], ohms: float = SOURCE_OHM) -> dict:
    return {"id": net.lower(), "net": net, "kind": "pwl", "value": points[0][1], "resistance_ohm": ohms,
            "points": [list(point) for point in points]}


def drawing(amperes: float, knee_v: float) -> dict:
    return {"id": "load", "net": "RAIL", "current": {"kind": "dc", "value": amperes, "knee_v": knee_v}}


def resistive(ohms: float) -> dict:
    return {"id": "load", "net": "RAIL", "resistance_ohm": ohms}


@dataclass(frozen=True)
class Waves:
    """Every sample of a run. Integrals are trapezoidal, between two interpolated moments."""

    times: list[float]
    traces: dict[str, list[float]] = field(repr=False)

    def __getitem__(self, name: str) -> list[float]:
        return self.traces[name]

    def at(self, name: str, moment: float) -> float:
        return self._between(self[name], moment)

    def index(self, moment: float) -> int:
        """The first sample that is not before a moment."""
        return bisect_left(self.times, moment)

    def _between(self, values: list[float], moment: float) -> float:
        index = min(max(self.index(moment), 1), len(self.times) - 1)
        before, after = self.times[index - 1], self.times[index]
        share = 0.0 if after == before else (moment - before) / (after - before)
        return values[index - 1] + share * (values[index] - values[index - 1])

    def window(self, name: str, start: float, end: float) -> list[float]:
        return [value for time, value in zip(self.times, self[name], strict=True) if start <= time <= end]

    def integral(self, amount: Callable[[int], float], start: float, end: float) -> float:
        """The integral of a quantity that amount gives at the index of a sample."""
        values = [amount(index) for index in range(len(self.times))]
        inside = [(time, value) for time, value in zip(self.times, values, strict=True) if start < time < end]
        points = [(start, self._between(values, start)), *inside, (end, self._between(values, end))]
        return sum((after - before) * (first + last) / 2 for (before, first), (after, last) in pairwise(points))

    def recent_highest(self, values: list[float], span_s: float) -> list[float]:
        """The highest value of the last span_s up to each sample."""
        candidates, highest = deque(), []
        for index, value in enumerate(values):
            while candidates and values[candidates[-1]] <= value:
                candidates.pop()
            candidates.append(index)
            while self.times[candidates[0]] < self.times[index] - span_s:
                candidates.popleft()
            highest.append(values[candidates[0]])
        return highest

    def energy(self, volts: list[float], amperes: list[float]) -> list[float]:
        """What has flowed with a voltage and a current up to each sample.

        It multiplies the means over a step. Then the currents at a net add up to zero as they do in the solver, and with
        trapezoidal integration a capacitor gains exactly what its voltages say, however long the step is.
        """
        steps = pairwise(zip(self.times, volts, amperes, strict=True))
        return list(accumulate(((after - before) * (u + v) / 2 * (i + j) / 2 for (before, u, i), (after, v, j) in steps), initial=0.0))

    def mean(self, name: str, start: float, end: float) -> float:
        return self.integral(self[name].__getitem__, start, end) / (end - start)

    def crossing(self, name: str, level: float, start: float = 0.0) -> float:
        """The interpolated time after start at which a trace first passes a level."""
        values = self[name]
        for index in range(1, len(values)):
            if self.times[index] > start and (values[index - 1] < level) != (values[index] < level):
                share = (level - values[index - 1]) / (values[index] - values[index - 1])
                return self.times[index - 1] + share * (self.times[index] - self.times[index - 1])
        raise AssertionError(f"{name} does not pass {level:g} after {start:g} s")


@dataclass(frozen=True)
class Pulse:
    """One pulse at the switch pin, and how long the pin stays away from the input after it."""

    start: float
    high_s: float
    low_s: float


def pulses(waves: Waves, level: float) -> list[Pulse]:
    """The whole pulses of a run. The pin is high above the level, which lies between the output and the input.

    Where the coil runs empty the pin rings for some picoseconds from one solver step to the next. That is no pulse.
    """
    phase, times = waves["phase"], waves.times
    edges = []
    for index in range(1, len(times)):
        if (phase[index - 1] > level) != (phase[index] > level):
            share = (level - phase[index - 1]) / (phase[index] - phase[index - 1])
            edges.append((times[index - 1] + share * (times[index] - times[index - 1]), phase[index] > level))
    if edges and not edges[0][1]:
        edges.pop(0)
    moments = [moment for moment, _ in edges]
    highs = [(rise, fall) for rise, fall in zip(moments[::2], moments[1::2], strict=False) if fall - rise > RINGING_S]
    return [Pulse(rise, fall - rise, following - fall) for (rise, fall), (following, _) in pairwise(highs)]


def source_probe(source: dict) -> dict:
    """The current into a source, as the contract counts it. What the source gives has the other sign."""
    return {"id": f"into-{source['id']}", "kind": "current", "source": source["id"]}


def board_balance(converter: Converter, waves: Waves, sources: list[dict], load_ohm: float, input_f: float) -> tuple[list[float], list[float]]:
    """What the converter has taken up to each sample, and the energy that has moved by then.

    Added up from the board around it: what the sources gave, less what both capacitors and the coil gained and what the
    resistors took. The converter's own input current takes no part.
    """
    bus, output, coil, phase = (waves[name] for name in ("input-voltage", "output", "coil", "phase"))
    feeds = [(bus if source["net"] == "BUS" else output, [-into for into in waves[source_probe(source)["id"]]]) for source in sources]
    used = [volts * (1 / load_ohm + converter.divider_a / converter.nominal_v) for volts in output]
    others = [amperes for source, (_, amperes) in zip(sources, feeds, strict=True) if source["net"] == "RAIL"]
    charging = [sum(currents) - drawn for drawn, *currents in zip(used, coil, *others, strict=True)]
    in_series = [amperes * converter.output_ohm for amperes in charging]

    def stored(index: int) -> float:
        inside = output[index] - in_series[index]
        return (input_f * bus[index] ** 2 + converter.output_f * inside**2 + converter.inductance * coil[index] ** 2) / 2

    given = [waves.energy(volts, amperes) for volts, amperes in feeds]
    heat = [waves.energy(output, used), waves.energy(in_series, charging), waves.energy([amperes * converter.coil_ohm for amperes in coil], coil)]
    taken = [sum(now) - sum(lost) - stored(index) + stored(0) for index, (now, lost) in enumerate(zip(zip(*given, strict=True), zip(*heat, strict=True), strict=True))]
    flows = [*feeds, (phase, coil)]
    moved = [waves.energy([abs(volt) for volt in volts], [abs(ampere) for ampere in amperes]) for volts, amperes in flows]
    return taken, [sum(now) for now in zip(*moved, strict=True)]


def random_solver(rng: random.Random, finest_s: float, coarsest_s: float) -> dict:
    """Solver settings anywhere in the contract. The caller names the coarsest step that still shows what it measures."""
    solver = {"method": rng.choice([None, "trap", "gear"]), "reltol": rng.choice([None, 1e-2, 1e-4, 1e-6])}
    return {"step_s": _log_uniform(rng, finest_s, coarsest_s), "solver": {key: value for key, value in solver.items() if value is not None}}


def simulate(circuit: dict) -> Waves:
    wave = solve(circuit, {}).wave
    return Waves(wave["x"], {trace["name"]: trace["values"] for trace in wave["traces"]})
