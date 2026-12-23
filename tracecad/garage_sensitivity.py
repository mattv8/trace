"""Condition-bound, nonqualifying sensitivity predictions from native ngspice samples."""

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from types import MappingProxyType

from . import lab
from .garage_characterization import (
    Series,
    independent_variants,
    resolve,
    solver_hysteresis,
)
from .lab_garage import (
    HYSTERESIS_FLOOR_V,
    USB_SCENARIOS,
    GarageSettings,
    _parameters,
    netlist,
    solve,
)
from .lab_garage_parts import ASSUMPTIONS, BULK_STORAGE, FEEDFORWARD

_CAPS = {
    "input_c": ("C10", "C18"), "output_c": ("C13", "C16", "C17"),
    "mux_c": ("C15",), "rail_c": ("C25", "C26", "C22", "C23"),
    "usb_c": ("C20",), "ldo_c": ("C14", "C21"), "feedforward_c": ("C27",),
    "enable_c": ("C24",), "bank_c": ("C28",),
}
_REFS = {"efficiency": "U2", "mux_hysteresis": "U3", "gpio_r": "U1", "feed_r": "U1"}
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
    if lab.circuit_model(design) is not lab.GARAGE:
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
        runs.append(Prediction(name, deck, hashlib.sha256(deck.encode()).hexdigest(), context, _json(params),
                               provenance, vectors.version, note,
                               MappingProxyType({key: tuple(value) for key, value in vectors.items()})))
    return Sensitivity(tuple(runs))
