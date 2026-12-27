"""Condition-bound, nonqualifying sensitivity predictions from native ngspice samples.

`predict` moves one supplied characterization at a time. `transfer_problem` describes a joint study
of the supply transfer, in which every value that the Lab's corners move varies independently.
"""

import argparse
import hashlib
import json
import math
import re
import time
from array import array
from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from functools import partial
from types import MappingProxyType

from tracecad import lab
from tracecad.cli import example
from tracecad.sim.characterization.series import (
    Series,
    independent_variants,
    resolve,
    solver_hysteresis,
)
from tracecad.sim.matrix import Case, Outcome, Unavailable, solver_build
from tracecad.sim.study.command import add_arguments, execute
from tracecad.sim.study.engine import REFINEMENT, Problem
from tracecad.sim.study.reach import refuse_idle
from tracecad.sim.study.report import Objective
from tracecad.sim.study.space import Space
from tracecad.sim.study_contracts import Extremes, OneAtATime, Parameter, Plan, Search

from .model import (
    _INTEGRATION,
    _TIMEOUT_S,
    CORNERS,
    DRIVE_COMMAND_S,
    GARAGE,
    HYSTERESIS_FLOOR_V,
    USB_SCENARIOS,
    GarageSettings,
    LabUnavailable,
    _parameters,
    _solve_robustly,
    netlist,
    solve,
)
from .parts import ASSUMPTIONS, BULK_STORAGE, FEEDFORWARD, PARTS
from .rmt import pulses as command_pulses

_CAPS = {
    "input_c": ("C10", "C18"), "output_c": ("C13", "C16", "C17"),
    "mux_c": ("C15",), "rail_c": ("C25", "C26", "C22", "C23"),
    "usb_c": ("C20",), "ldo_c": ("C14", "C21"), "feedforward_c": ("C27",),
    "enable_c": ("C24",), "bank_c": ("C28",),
}
_REFS = {"efficiency": "U2", "mux_hysteresis": "U3", "gpio_r": "U1", "feed_r": "U1"}
_LAB_CORNERS = "Lowest and highest value of the Lab's corners, from the limits and assumptions in tracecad/circuits/garage/parts.py."
_LIMITATION = ("Exploratory simulation, not qualification or physical measurement. "
               "Nominal operating points are approximations held constant through the transient; actual conditions vary. "
               "GPIO current and drive strength are supplied declarations, not controlled by this model.")


@dataclass(frozen=True)
class Input:
    series: Series
    conditions: dict[str, float]


@dataclass(frozen=True)
class Prediction:
    name: str
    deck: str
    deck_sha256: str
    conditions_json: str
    parameters_json: str
    characterization_json: str
    solver_version: str
    numerical_note: str | None
    vectors: Mapping[str, tuple[float, ...]]


@dataclass(frozen=True)
class Sensitivity:
    runs: tuple[Prediction, ...]
    limitation: str = _LIMITATION


def _json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _capacitor_group(ref: str, parameters: dict) -> str:
    if ref == "C19":
        return "priority_c" if "priority_c" in parameters else "output_c"
    for name, refs in _CAPS.items():
        if ref in refs and ref in parameters["r"]:
            return name
    raise ValueError("capacitor not represented by this model")


def _check_conditions(item: Input, settings: dict, parameters: dict) -> None:
    condition = item.conditions
    parameter, ref = item.series.parameter, item.series.ref
    expected = {"temperature_c": settings["temperature_c"]}
    buck_powered = settings["scenario"] != "usb" and settings["fault"] != "open_fuse" and settings["voltage"] > 0
    usb_powered = settings["scenario"] in USB_SCENARIOS and settings["usb_voltage"] > 0
    if parameter == "efficiency":
        if not buck_powered:
            raise ValueError("efficiency requires a powered accessory input condition")
        expected.update(input_v=settings["voltage"], output_v=3.3, load_a=settings["load_ma"] / 1000)
    elif parameter in {"gpio_r", "mux_hysteresis"}:
        if not (buck_powered or usb_powered):
            raise ValueError(f"{parameter} requires a powered supply condition")
        expected["supply_v"] = 3.3
    elif parameter == "capacitance_ratio":
        aggregate = _capacitor_group(ref, parameters)
        if aggregate == "input_c":
            bias = settings["voltage"] if buck_powered else 0.0
        elif aggregate == "usb_c":
            bias = settings["usb_voltage"] if usb_powered else 0.0
        elif aggregate == "priority_c":
            r = parameters["r"]
            bias = 3.3 * r["R13"] / (r["R12"] + r["R13"]) if buck_powered else 0.0
        elif aggregate == "feedforward_c":
            bias = 3.3 - parameters["reference"] if buck_powered else 0.0
        elif aggregate == "output_c":
            bias = 3.3 if buck_powered else 0.0
        elif aggregate == "ldo_c":
            bias = 3.3 if usb_powered else 0.0
        else:
            bias = 3.3 if buck_powered or usb_powered else 0.0
        expected["bias_v"] = bias
    if any(not isinstance(condition.get(key), (int, float)) or
           not math.isclose(condition[key], value, rel_tol=1e-9, abs_tol=1e-12)
           for key, value in expected.items()):
        raise ValueError(f"{parameter}:{ref} operating condition does not match nominal run")


def predict(design: dict, settings: dict, pulses: dict[str, float], inputs: list[Input],
            *, corner: str = "nominal") -> Sensitivity:
    """Run nominal and independent uncertainty endpoints; all runs use the same operating setup."""
    if lab.circuit_model(design) is not GARAGE:
        raise ValueError("circuit does not match the built-in garage model")
    settings = GarageSettings.model_validate(settings).model_dump()
    if corner not in ("nominal", "low", "high"):
        raise ValueError("invalid corner")
    base = _parameters(design, settings, corner)
    resolved = {}
    for item in inputs:
        series = item.series
        if series.route is not None and (series.parameter != "feed_r" or series.route.source != ("U3", "7")
                                         or series.route.destination != ("U1", "3")):
            raise ValueError("routed feed must connect the mux output U3.7 to the ESP32 supply U1.3")
        key = f"{series.parameter}:{series.ref}"
        if key in resolved:
            raise ValueError("duplicate characterization")
        if series.parameter != "capacitance_ratio" and _REFS.get(series.parameter) != series.ref:
            raise ValueError("part is not represented by this model parameter")
        _check_conditions(item, settings, base)
        resolved[key] = resolve(series, design, item.conditions)
    nominal = {key: value.value for key, value in resolved.items()}
    variants = [("nominal", nominal), *independent_variants(resolved, nominal)]
    context = _json({"design": design, "settings": settings, "pulses": pulses, "corner": corner})
    provenance = _json([{"parameter": r.parameter, "ref": r.ref, "value": r.value,
                         "uncertainty": r.uncertainty, "unit": r.unit, "provenance": r.provenance,
                         "source": r.source, "conditions": r.conditions,
                         "series": asdict(item.series)}
                        for item, r in zip(inputs, resolved.values(), strict=True)])
    runs = []
    for name, values in variants:
        params = {**base, "r": dict(base["r"])}
        for key, value in values.items():
            parameter, ref = key.split(":")
            if parameter == "capacitance_ratio":
                aggregate = _capacitor_group(ref, params)
                assumption = "input_ceramic_bias_derating" if aggregate == "input_c" else "ceramic_bias_derating"
                baseline = ASSUMPTIONS[assumption]
                if "bank_c" in params:
                    baseline = FEEDFORWARD if ref == "C27" else BULK_STORAGE.get(ref, baseline)
                params[aggregate] += params["r"][ref] * (value - getattr(baseline, corner))
            else:
                params[parameter] = value
        params["mux_hysteresis"], note = solver_hysteresis(params["mux_hysteresis"], HYSTERESIS_FLOOR_V)
        deck, stop = netlist(design, settings, pulses, corner, parameters=params)
        vectors = solve(deck, stop)
        runs.append(Prediction(name, deck, _sha256(deck), context, _json(params),
                               provenance, vectors.version, note,
                               MappingProxyType({key: tuple(value) for key, value in vectors.items()})))
    return Sensitivity(tuple(runs))


def transfer_problem(settings: GarageSettings) -> Problem:
    """A joint study of the 3.3 V rail while the board loses its accessory supply during a door command.

    The Lab's corners move all values to their weak or strong end at once. Here each value takes any
    place between the same ends, and so do four values that every corner keeps at their typical level.
    """
    design, settings, supply = example("garage-controller"), settings.model_dump(), PARTS["ESP32-MINI-1"]["supply_voltage"]
    plan = Plan(parameters=[*_lab_ranges(design, settings), *_typical_only()],
                one_at_a_time=OneAtATime(), extremes=Extremes(), search=Search(max_runs=600))
    names = [parameter.id for parameter in plan.parameters]
    refuse_idle(Space(plan), [(name, "the deck") for name in names],
                lambda levels: _transfer_deck(design, settings, dict(zip(names, levels, strict=True))))
    return Problem(
        name="garage-transfer", plan=plan, evaluate=partial(solve_transfer, design, settings), refinable=True,
        objectives=(Objective("rail-lowest", "minimum", supply.min, "V"), Objective("rail-highest", "maximum", supply.max, "V")),
        identity={"design_sha256": _sha256(_json(design)), "settings": _json(settings)})


def solve_transfer(design: dict, settings: dict, case: Case) -> Outcome:
    """Solve the deck with the values of one case and watch the rail from the start of the command."""
    inputs = dict(case.axes)
    refinement = inputs.pop(REFINEMENT, None)
    deck, stop = _transfer_deck(design, settings, inputs)
    if refinement is not None:
        deck = _refined(deck, refinement)
    try:
        vectors = _solve_robustly(deck, stop, time.monotonic() + len(_INTEGRATION) * _TIMEOUT_S)
    except LabUnavailable as error:
        raise Unavailable(str(error)) from error
    start = bisect_left(vectors["time"], DRIVE_COMMAND_S)
    rail, running = vectors["v(3V3)"][start:], vectors["v(run)"][start:]
    findings = [] if min(running) > 0.5 else ["the MCU stops during the command or the transfer"]
    waveform = b"".join(name.encode() + b"\0" + array("d", vectors[name]).tobytes() for name in sorted(vectors))
    return {"rail-lowest": min(rail), "rail-highest": max(rail)}, findings, {
        "solver": f"{vectors.version} {solver_build()}", "method": vectors.method,
        "compiled_sha256": _sha256(deck), "waveform_sha256": hashlib.sha256(waveform).hexdigest()}


def _transfer_deck(design: dict, settings: dict, values: Mapping[str, float]) -> tuple[str, float]:
    parameters = _parameters(design, settings, "nominal")
    resistors = parameters["r"]
    for name, value in values.items():
        (resistors if name in resistors else parameters)[name] = value
    return netlist(design, settings, command_pulses(), "nominal", parameters=parameters)


def _refined(deck: str, divisor: float) -> str:
    """The deck with a shorter longest step and a tenth of the tolerance, to tell the circuit from its numerics."""
    deck, steps = re.subn(r"(?m)^(tran \S+ \S+ 0 )(\S+)( uic)$", lambda line: f"{line[1]}{float(line[2]) / divisor:.9g}{line[3]}", deck)
    deck, tolerances = re.subn(r"(?<= reltol=)\S+", lambda value: f"{float(value[0]) / 10:.9g}", deck)
    if (steps, tolerances) != (1, 1):
        raise ValueError("the garage deck does not state one longest step and one tolerance")
    return deck


def _lab_ranges(design: dict, settings: dict) -> list[Parameter]:
    corners = [_parameters(design, settings, corner) for corner in CORNERS]
    nominal, *others = ({**{name: value for name, value in corner.items() if name != "r"}, **corner["r"]} for corner in corners)
    ranges = {name: (value, *(other[name] for other in others)) for name, value in nominal.items()}
    return [Parameter(id=name, unit="SI", nominal=values[0], low=min(values), high=max(values),
                      provenance="calculation", source=_LAB_CORNERS)
            for name, values in ranges.items() if min(values) < max(values)]


def _typical_only() -> list[Parameter]:
    """Values without a published spread, or with one that the Lab's corners leave out."""
    mux, monitor = PARTS["TPS2116"], PARTS["TPS3808G01"]
    delay, response = mux["switchover_time"], monitor["assert_delay"]
    blocking, hysteresis = mux["reverse_blocking_threshold"], monitor["hysteresis"]
    return [
        Parameter(id="mux_switchover", unit="s", nominal=delay.typ, low=delay.typ, high=2 * delay.typ, provenance="assumption",
                  source=f"{delay.source}: typical value only. Twice that is assumed, as in the transfer gate."),
        Parameter(id="sense_assert", unit="s", nominal=response.typ, low=5e-6, high=2 * response.typ, provenance="assumption",
                  source=(f"{response.source}: no limit, and two typical values at 5 % overdrive, 20 us in table 6.6 and 9.9 us in "
                          "figure 6-5. Half of the smaller to twice the larger is assumed, at any overdrive.")),
        Parameter(id="mux_blocking", unit="V", nominal=blocking.typ, low=blocking.typ, high=blocking.max,
                  provenance="datasheet", source=blocking.source),
        Parameter(id="sense_hysteresis", unit="ratio", nominal=hysteresis.typ, low=hysteresis.typ, high=hysteresis.max,
                  provenance="datasheet", source=hysteresis.source)]


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tracecad.circuits.garage.sensitivity", description=(
        "Vary all values of the built-in garage model together while the board changes from accessory supply to USB."))
    parser.add_argument("--voltage", type=float, default=12.0, help="accessory supply (default 12 V)")
    parser.add_argument("--load-ma", type=float, default=500.0, help="current of the 3.3 V rail (default 500 mA)")
    parser.add_argument("--temperature-c", type=float, default=25.0, help="widens the resistor limits (default 25 degC)")
    add_arguments(parser)
    options = parser.parse_args(arguments)
    try:
        return execute(transfer_problem(GarageSettings(
            scenario="handover_command", voltage=options.voltage, load_ma=options.load_ma,
            temperature_c=options.temperature_c)), options)
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
