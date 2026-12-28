"""Step-down converter designs for the public simulation path, built from electrical values."""

import math
import random
import re
import subprocess
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np
from converter_reference import Control, Plant, dropout_voltage

from tracecad.sim import models, service
from tracecad.sim.backends import ngspice
from tracecad.sim.compiler import compile_circuit
from tracecad.sim.contracts import SimulationSpec
from tracecad.sim.devices import buck_loop
from tracecad.sim.devices.buck_loop import LoopGain

_GROUND_ROLES = {"gnd", "pgnd", "pg"}
INJECTION_OHM = 10.0


@dataclass(frozen=True)
class Converter:
    """One controller with its external parts. The model decides between the averaged and the switching form."""

    model: str
    vin: float
    inductance: float
    winding_ohm: float
    capacitance: float
    esr_ohm: float
    top_ohm: float
    bottom_ohm: float
    rated_a: float
    parameters: dict = field(default_factory=dict)
    feedforward_f: float | None = None
    inductance_curve: list | None = None

    def value(self, parameter: str) -> float:
        return self.parameters.get(parameter, models.inspect(self.model)["parameters"][parameter])

    @property
    def period(self) -> float:
        return 1 / self.value("switching_frequency")

    @property
    def output_v(self) -> float:
        return self.value("reference") * (1 + (self.top_ohm + INJECTION_OHM) / self.bottom_ohm)

    def supply(self, **changes) -> dict:
        return {"id": "supply", "net": "FEED", "kind": "dc", "value": self.vin, **changes}


# Four unrelated converters. Only the last one is a product; its external parts are TI's 5 V application.
GENERIC = Converter("buck_averaged", vin=12.0, inductance=2.2e-6, winding_ohm=8e-3, capacitance=100e-6, esr_ohm=2e-3,
                    top_ohm=12.5e3, bottom_ohm=10e3, rated_a=3.0)
HIGH_VOLTAGE = Converter(
    "buck_averaged", vin=48.0, inductance=47e-6, winding_ohm=40e-3, capacitance=66e-6, esr_ohm=5e-3,
    top_ohm=140e3, bottom_ohm=10e3, rated_a=2.0, parameters={
        "switching_frequency": 200e3, "amplifier_gm": 600e-6, "compensation_capacitance": 3.3e-9, "current_gain": 4.0,
        "slope_compensation": 2.6e5, "peak_limit": 4.5, "valley_limit": 3.2, "minimum_peak": 0.35,
        "high_resistance": 0.12, "low_resistance": 0.08, "dead_time": 30e-9, "minimum_on": 150e-9, "minimum_off": 200e-9,
        "maximum_on": 20e-6})
FAST = Converter(
    "buck_averaged", vin=5.0, inductance=0.33e-6, winding_ohm=5e-3, capacitance=88e-6, esr_ohm=1e-3,
    top_ohm=2.5e3, bottom_ohm=10e3, rated_a=5.0, parameters={
        "switching_frequency": 1.5e6, "amplifier_gm": 400e-6, "compensation_resistance": 10e3, "current_gain": 15.0,
        "slope_compensation": 3e6, "peak_limit": 10.0, "valley_limit": 8.0, "minimum_peak": 0.8, "zero_cross": 0.1,
        "high_resistance": 0.02, "low_resistance": 0.012, "dead_time": 8e-9, "minimum_on": 40e-9, "minimum_off": 60e-9,
        "maximum_on": 5e-6})
REGULATOR = Converter("lmr36510a", vin=24.0, inductance=22e-6, winding_ohm=0.09965, capacitance=30e-6, esr_ohm=2e-3,
                      top_ohm=80.4e3, bottom_ohm=20e3, rated_a=1.0)
# With the current limit of TI's simulation model SNVMBX9 Rev. A, which gives the slope compensation back.
RECOVERY = {"slope_recovery": 200.0, "slope_after_period": 0.225}
RECOVERING = replace(REGULATOR, parameters=RECOVERY)
_SWITCHING = {"buck_averaged": "buck_switching", "lmr36510a": "lmr36510a_switching"}


def switching(averaged: Converter, load_a: float) -> Converter:
    """The same converter cycle by cycle, starting near regulation with this load, or from rest without one."""
    start = {"initial_load": load_a} if load_a else {}
    return replace(averaged, model=_SWITCHING[averaged.model], parameters={**averaged.parameters, **start})


def random_converter(source: random.Random) -> Converter:
    """An unrelated but sensible design: 160 kHz to 2 MHz, 0.5 to 10 A, up to 60 V in."""
    while True:
        frequency = 10**source.uniform(5.2, 6.3)
        reference, rated = source.choice([0.5, 0.6, 0.8, 1.0, 1.25]), 10**source.uniform(-0.3, 1.0)
        output = max(source.choice([1.0, 1.2, 1.8, 2.5, 3.3, 5.0, 9.0, 12.0]), 1.02 * reference)
        vin = min(max(output * source.uniform(1.25, 8), 4.5), 60)
        duty, period = output / vin, 1 / frequency
        shortest_on, shortest_off = min(60e-9, 0.1 * period), min(70e-9, 0.12 * period)
        if duty * period > 1.4 * shortest_on and (1 - duty) * period > 1.6 * shortest_off:
            break
    ripple = source.uniform(0.25, 0.5) * rated
    inductance = output * (1 - duty) / (ripple * frequency)
    crossover = frequency / source.uniform(10, 25)
    capacitance = source.uniform(0.8, 2.5) * rated / (crossover * 2 * math.pi * output * 0.04)
    gain, resistance = source.choice([1.0, 4.0, 10.0]), 20e3
    zero = crossover / source.uniform(3, 8)
    return Converter(
        "buck_averaged", vin=vin, inductance=inductance, winding_ohm=0.02 * output / rated, capacitance=capacitance,
        esr_ohm=2e-3 / math.sqrt(rated), top_ohm=10e3 * (output / reference - 1), bottom_ohm=10e3, rated_a=rated,
        parameters={
            "switching_frequency": frequency, "reference": reference, "current_gain": gain,
            "amplifier_gm": 2 * math.pi * crossover * capacitance * output / reference / (resistance * gain),
            "amplifier_resistance": 100 * resistance, "compensation_resistance": resistance,
            "compensation_capacitance": 1 / (2 * math.pi * zero * resistance),
            "compensation_hf_capacitance": period / (2 * math.pi * resistance),
            "slope_compensation": output / inductance * source.uniform(0.5, 1.5),
            "peak_limit": 1.9 * rated + 1.5 * output / inductance * period, "valley_limit": 1.4 * rated,
            "minimum_peak": 0.6 * ripple, "zero_cross": 0.02 * rated, "light_load_rise": source.uniform(0.002, 0.01),
            "high_resistance": 0.03 * output / rated, "low_resistance": 0.02 * output / rated,
            "dead_time": 0.2 * shortest_on, "minimum_on": shortest_on, "minimum_off": shortest_off,
            "maximum_on": 5 * period, "soft_start": 1e-3})


def reference_control(converter: Converter) -> Control:
    names = {"frequency": "switching_frequency", "reference": "reference", "gm": "amplifier_gm",
             "output_ohm": "amplifier_resistance", "compensation_ohm": "compensation_resistance",
             "compensation_f": "compensation_capacitance", "rolloff_f": "compensation_hf_capacitance",
             "slope": "slope_compensation", **{name: name for name in (
                 "current_gain", "valley_limit", "minimum_peak", "zero_cross", "minimum_on", "minimum_off", "maximum_on")}}
    if "slope_recovery" in models.inspect(converter.model)["parameters"]:
        names |= {"recovery_pulses": "slope_recovery", "late_slope": "slope_after_period"}
    dead_time = converter.value("dead_time")
    return Control(**{field: converter.value(parameter) for field, parameter in names.items()},
                   rise_delay=dead_time + converter.value("overlap_time"), fall_delay=dead_time)


def reference_plant(converter: Converter, load_ohm: float) -> Plant:
    optional = {"feedforward_f": converter.feedforward_f} if converter.feedforward_f else {}
    return Plant(vin=converter.vin, inductance=converter.inductance, winding_ohm=converter.winding_ohm,
                 capacitance=converter.capacitance, esr_ohm=converter.esr_ohm, load_ohm=load_ohm,
                 top_ohm=converter.top_ohm + INJECTION_OHM, bottom_ohm=converter.bottom_ohm, high_ohm=converter.value("high_resistance"),
                 low_ohm=converter.value("low_resistance"), diode_v=converter.value("diode_voltage"), **optional)


def settled_output(converter: Converter, vin: float, load_a: float) -> float:
    """The regulated output, or the dropout voltage of the input that the converter really gets."""
    lowest = dropout_voltage(vin, load_a, reference_plant(converter, 1.0), reference_control(converter))
    return min(converter.output_v, lowest)


def with_parts(circuit: dict, *parts: tuple[dict, dict]) -> dict:
    spec = circuit["simulation_spec"]
    bindings = {component["ref"]: binding for component, binding in parts}
    return {"components": [*circuit["components"], *(component for component, _ in parts)],
            "simulation_spec": {**spec, "bindings": {**spec["bindings"], **bindings}}}


def design(converter: Converter, bench: dict, input_capacitor: dict | None = None) -> dict:
    """A board with this converter and one testbench; pad numbers and net names are arbitrary."""
    model = models.inspect(converter.model)
    roles = {"vin": "FEED", "en": "START", "fb": "TAP", "sw": "PHASE", "boot": "PHASE", "vcc": "BIAS"}
    nets = {role: "RETURN" if role in _GROUND_ROLES else roles[role] for role in model["terminals"]}
    pads = model["pin_map"] or {role: str(11 - 2 * n) for n, role in enumerate(model["terminals"])}
    parts = [part("U4", nets, pads, converter.model, converter.parameters, mpn=model["mpn"], footprint=model["footprint"])]
    parts += [
        passive("L9", "inductor", "PHASE", "RAIL", converter.inductance),
        passive("C6", "capacitor", "RAIL", "RETURN", converter.capacitance),
        passive("R3", "resistor", "SENSE", "TAP", converter.top_ohm),
        passive("R8", "resistor", "TAP", "RETURN", converter.bottom_ohm),
        passive("R5", "resistor", "RAIL", "SENSE", INJECTION_OHM),
        passive("R7", "resistor", "FEED", "START", 1e3),
    ]
    if converter.feedforward_f:
        parts.append(passive("C2", "capacitor", "SENSE", "TAP", converter.feedforward_f))
    if "BIAS" in nets.values():
        parts.append(passive("C1", "capacitor", "BIAS", "RETURN", 1e-6))
    variations = {"L9": {"esr_ohm": converter.winding_ohm}, "C6": {"esr_ohm": converter.esr_ohm}}
    if converter.inductance_curve:
        variations["L9"]["bias"] = converter.inductance_curve
    if input_capacitor:
        parts.append(passive("C4", "capacitor", "FEED", "RETURN", input_capacitor["value"]))
        variations["C4"] = {key: value for key, value in input_capacitor.items() if key != "value"}
    nominal = {"id": "nominal", "variations": variations}
    return {
        "components": [component for component, _ in parts],
        "simulation_spec": {
            "version": 1,
            "ground": "RETURN",
            "bindings": {component["ref"]: binding for component, binding in parts},
            "testbenches": [{"id": "bench", "corners": [nominal], **bench}],
        },
    }


def raised_return(circuit: dict, volts: float) -> dict:
    """The same circuit, with its return and every voltage in it held this far above the simulation ground.

    The source that holds it carries no current. Without a resistance the solver would take the rounding of the output
    capacitor for an error of that current and might stop.
    """
    link, binding = passive("R99", "resistor", "RETURN", "EARTH", 1e6)
    spec = circuit["simulation_spec"]
    bench = spec["testbenches"][0]
    raised = {
        **bench,
        "sources": [*({"return_net": "RETURN", **source} for source in bench["sources"]),
                    {"id": "raise", "net": "RETURN", "kind": "dc", "value": volts, "resistance_ohm": 1e-3}],
        "loads": [{"return_net": "RETURN", **load} for load in bench.get("loads", [])],
        "probes": [{"return_net": "RETURN", **probe} if probe["kind"] == "voltage" else probe for probe in bench["probes"]],
        **({"initial_v": {net: value + volts for net, value in bench["initial_v"].items()}} if "initial_v" in bench else {}),
    }
    return {"components": [*circuit["components"], link],
            "simulation_spec": {**spec, "ground": "EARTH", "bindings": {**spec["bindings"], "R99": binding},
                                "testbenches": [raised]}}


def part(ref: str, nets: dict, pads: dict, model: str, parameters: dict, **identity) -> tuple[dict, dict]:
    component = {"ref": ref, "pins": {pads[role]: net for role, net in nets.items()}, **identity}
    return component, {"model": model, "pin_map": {role: pads[role] for role in nets}, "parameters": parameters}


def passive(ref: str, kind: str, first: str, second: str, value: float) -> tuple[dict, dict]:
    return part(ref, {"p": first, "n": second}, {"p": "1", "n": "2"}, kind, {}, value=f"{value:.9g}")


def injection(**wave) -> dict:
    """A source in the feedback path, across the injection resistor."""
    return {"id": "inject", "net": "SENSE", "return_net": "RAIL", "kind": "dc", "value": 0.0, "resistance_ohm": 1e-3, **wave}


PROBES = [
    {"id": "output", "kind": "voltage", "net": "RAIL"},
    {"id": "phase", "kind": "voltage", "net": "PHASE"},
    {"id": "inductor", "kind": "device_current", "ref": "U4", "observable": "inductor"},
    {"id": "input", "kind": "device_current", "ref": "U4", "observable": "input"},
]


def solve(converter: Converter, bench: dict, input_capacitor: dict | None = None) -> dict[str, np.ndarray]:
    return waveforms(design(converter, {"probes": PROBES, "sources": [converter.supply()], **bench}, input_capacitor))


def waveforms(circuit: dict) -> dict[str, np.ndarray]:
    """Every solver sample by probe name; `x` is the axis."""
    solution = service.solve(circuit, {}, ngspice.MAX_TIMEOUT_SECONDS)
    traces = {trace["name"]: np.array(trace["values"]) for trace in solution.wave["traces"]}
    return {"x": np.array(solution.wave["x"]), **traces}


def inner_states(circuit: dict, labels: tuple[str, ...], folder: Path, currents: tuple[str, ...] = ()) -> dict[str, np.ndarray]:
    """Nodes inside the only converter of a circuit, which no probe shows, at every solver sample; `x` is the time.

    `currents` adds its observable currents, so that all of them belong to the same samples. ngspice also writes the samples
    of a run that it has given up, so the last one must be at the end.
    """
    spec = SimulationSpec.model_validate(circuit["simulation_spec"]).model_dump(exclude_none=True)
    bench = spec["testbenches"][0]
    deck = compile_circuit({**circuit, "simulation_spec": spec}, bench, bench["corners"][0])["deck"]
    index = re.search(r"^bbuckrunz(\d+) ", deck, re.MULTILINE)[1]
    vectors = " ".join([*(f"v(buck{label}z{index})" for label in labels), *(f"i(v{name}z{index})" for name in currents)])
    control = [".control", "set wr_singlescale", "run", f"wrdata states.txt {vectors}", "quit", ".endc", ".end"]
    (folder / "circuit.cir").write_text("\n".join([deck, *control]))
    subprocess.run(["ngspice", "-n", "-b", "circuit.cir"], cwd=folder, capture_output=True, check=False, timeout=60)
    samples = np.loadtxt(folder / "states.txt")
    assert samples[-1, 0] > (1 - 1e-6) * bench["duration_s"], f"ngspice gave up at {samples[-1, 0]} s"
    return dict(zip(("x", *labels, *currents), samples.T, strict=True))


def small_signal_loop(converter: Converter, load: dict, *, start: float, stop: float, points: int = 400) -> LoopGain:
    bench = {"analysis": "ac", "sweep": {"start": start, "stop": stop, "points": points}, "loads": [load],
             "sources": [converter.supply(), injection(ac=1.0)]}
    return buck_loop.measure(design(converter, bench), {}, "inject")


def injected_loop(converter: Converter, load: dict, frequency: float) -> complex:
    """Loop gain at one frequency from a switching transient with a small injected sine."""
    period = converter.period
    settle, cycles = 260 * period, max(4, round(100 * frequency * period))
    bench = {"analysis": "tran", "duration_s": settle + cycles / frequency, "step_s": period / 50, "loads": [load],
             "solver": {"record_from_s": settle}, "initial_v": {"RAIL": converter.output_v},
             "sources": [converter.supply(), injection(kind="sine", amplitude=0.004 * converter.output_v,
                                                       frequency_hz=frequency)]}
    return buck_loop.measure(design(converter, bench), {}, "inject").gain[0]


def transient(converter: Converter, duration: float, *, step: float, loads: list[dict], record_from: float = 0.0,
              method: str = "trap", input_capacitor: dict | None = None, **bench) -> dict[str, np.ndarray]:
    solver = {"method": method, "max_step_s": step, **({"record_from_s": record_from} if record_from else {})}
    return solve(converter, {"analysis": "tran", "duration_s": duration, "step_s": step, "loads": loads,
                             "solver": solver, **bench}, input_capacitor)


def resistive(ohm: float) -> dict:
    return {"net": "RAIL", "id": "load", "resistance_ohm": ohm}


def current(value: float, **profile) -> dict:
    return {"net": "RAIL", "id": "load", "current": {"kind": "dc", "value": value, "knee_v": 0.3, **profile}}


def load_step(converter: Converter, low: float, high: float, at: float, back: float) -> dict:
    edge = 0.2 * converter.period
    return {"net": "RAIL", "id": "load", "current": {
        "kind": "pwl", "value": low, "knee_v": 0.3,
        "points": [[0, low], [at, low], [at + edge, high], [back, high], [back + edge, low]]}}


def pulses(wave: dict[str, np.ndarray], threshold: float) -> np.ndarray:
    """Start time, stop time, valley and peak current of every complete high-side pulse."""
    phase = wave["phase"]
    starts, stops = (np.nonzero(edge)[0] for edge in ((phase[:-1] < threshold) & (phase[1:] >= threshold),
                                                      (phase[:-1] >= threshold) & (phase[1:] < threshold)))
    stops = stops[stops > starts[0]]

    def at_crossing(before: np.ndarray, name: str) -> np.ndarray:
        share = (threshold - phase[before]) / (phase[before + 1] - phase[before])
        return wave[name][before] + share * (wave[name][before + 1] - wave[name][before])

    starts = starts[:len(stops)]
    return np.column_stack([at_crossing(starts, "x"), at_crossing(stops, "x"),
                            at_crossing(starts, "inductor"), at_crossing(stops, "inductor")])


def mean(wave: dict[str, np.ndarray], name: str, start: float, stop: float) -> float:
    inside = (wave["x"] >= start) & (wave["x"] <= stop)
    time = wave["x"][inside]
    return float(np.trapezoid(wave[name][inside], time) / (time[-1] - time[0]))
