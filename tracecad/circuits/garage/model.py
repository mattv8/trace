"""Transient ngspice model of the garage controller, built from datasheet limits.

One circuit is solved at nominal, low and high corners. Discrete states are
smooth hysteretic nodes because ideal switches abort the solver. Simulation is
not physical validation; see the report limitations.
"""

import bisect
import hashlib
import itertools
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from array import array
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Literal, get_args

from pydantic import Field

from tracecad import cosim
from tracecad.cosim import Drive
from tracecad.engine import Record
from tracecad.evidence import StimulusInput
from tracecad.lab_models import CircuitModel, FaultReplay, number, select
from tracecad.pintrace import PinTrace
from tracecad.sim.characterization.records import Limit

from . import policy
from .example import assemble
from .firmware import acceptance_profile
from .parts import (
    ASSUMPTIONS,
    BULK_STORAGE,
    FEEDFORWARD,
    PARTS,
    ROUTED_FEED,
    part_row,
)
from .rmt import CAPTURE, PINS, validate

CORNERS = ("nominal", "low", "high")
TRANSIENT_PATTERN = re.compile(r"(?m)^(tran \S+ \S+ 0 )(\S+)( uic)$")
RELTOL_PATTERN = re.compile(r"(options reltol=)(\S+)()")
RELTOL_VALUE_PATTERN = re.compile(r"(?<= reltol=)\S+")
_CHANNELS = ("door", "light", "lock")
_SERIES = {"door": "R1", "light": "R2", "lock": "R3"}
_PULLDOWN = {"door": "R4", "light": "R5", "lock": "R6"}
_PULSE_SPEC_S = {"door": 0.25, "light": 0.25, "lock": 2.2}
_INTERRUPTED = ("brownout", "reset", "crash")
DRIVE_COMMAND_S = 0.5
_COMMAND_S = DRIVE_COMMAND_S
_DISTURBANCE_S = (0.6, 0.75)
_RESET_END_S = 0.65
_RESTART_S = 0.55
_CRASH_S = 0.005
_SWEEP_S = 4.0
_SWEEP_STEP_S = 1e-3
_MUX_LEAK_A = 1e-3
# Settled mux-to-load excess measured 3.3–3.7 µA across 0–500 mA; allow 10% plus leakage.
_HANDOVER_LOAD_RELATIVE_TOLERANCE = 0.1
_MAX_DURATION_S = 60.0
_EDGE_S = 1e-6
DRIVE_LEAD_OUT_S = 0.1
_STATE_TAU_S = 5e-6
HYSTERESIS_FLOOR_V = 0.004
USB_SCENARIOS = ("usb", "both", "handover", "handover_command")
_MAX_POINTS = 1001
_TIMEOUT_S = 12
_BUDGET_S = 40
_MAX_OUTPUT_BYTES = 512 * 1024 * 1024
_MAX_DIAGNOSTIC_BYTES = 1024 * 1024
_LIMITED_EXEC = (
    "import os,resource,sys;"
    "cpu,fsize=int(sys.argv[1]),int(sys.argv[2]);"
    "resource.setrlimit(resource.RLIMIT_FSIZE,(fsize,fsize));"
    "resource.setrlimit(resource.RLIMIT_CPU,(cpu,cpu+1));"
    "os.execv(sys.argv[3],sys.argv[3:])"
)
_CLAMP_ERROR = 1e-4  # Ten times the relative tolerance of the solver.
# Gear is tried first; backward Euler is slower to converge on accuracy but never rings or stalls here.
_INTEGRATION = ("method=gear", "method=gear maxord=1")
_RISE_THRESHOLD = 0.55
_RISE_FACTOR = -math.log1p(-_RISE_THRESHOLD)
# Resistors whose larger value weakens LED drive or the supply path (+1), or strengthens it (-1).
_WEAKENING = {"R1": 1, "R2": 1, "R3": 1, "R4": -1, "R5": -1, "R6": -1, "R10": -1, "R11": 1, "R12": 1, "R13": -1}
_SCALE = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3, "": 1.0, "k": 1e3, "M": 1e6}
_VECTORS = (
    "v(ACC_IN)", "v(ACC_FUSED)", "v(ACC_PROTECTED)", "v(BUCK_3V3)", "v(MUX_PR1)", "v(USB_5V)", "v(USB_3V3)",
    "v(3V3)", "v(EN)", "v(BOOT)", "v(sel)", "v(run)", "i(Vl1)", "i(Vmux1)", "i(Vmux2)", "i(Vldo)", "i(Vload)",
    "i(Vacc)", "i(Vbuckin)", *(f"{kind}_{name})" for name in _CHANNELS for kind in ("v(gpio", "i(Vled", "i(Vloop")),
    *(f"v({name.upper()}_A,{name.upper()}_B)" for name in _CHANNELS),
)


class LabUnavailable(RuntimeError):
    """The solver could not produce a complete, finite solution."""


class MissingAcceptanceLimit(Exception):
    """A datasheet acceptance bound required by a check is missing."""


def _limit(value: float | None) -> float:
    if value is None:
        raise MissingAcceptanceLimit
    return value



def _value(text: object) -> float:
    """Parse a marked value such as 43.2k, 22uH or 4.7uF 100V; rating text after a space is ignored."""
    match = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*([pnuµmkM]?)(?:[FHΩ]|ohm)?(?:\s.*)?", str(text))
    if not match:
        raise LabUnavailable(f"unsupported component value {text!r}")
    return float(match.group(1)) * _SCALE[match.group(2)]


def _corner(limit: Limit, corner: str, weak: str = "max") -> float:
    """Pick typ for nominal, the weakening extreme for low and the opposite for high."""
    strong = "min" if weak == "max" else "max"
    wanted = {"nominal": "typ", "low": weak, "high": strong}[corner]
    picked = getattr(limit, wanted)
    return limit.typ if picked is None else picked


def _assumed(name: str, corner: str) -> float:
    return getattr(ASSUMPTIONS[name], corner)


def _duration(scenario: str, channel: str | None, pulses: dict[str, float]) -> float:
    if scenario == "decay":
        return _DISTURBANCE_S[0] + ASSUMPTIONS["accessory_decay_time"].nominal + 0.1
    if scenario in ("handover", "handover_command"):
        return _DISTURBANCE_S[0] + _RESTART_S + 0.1
    if scenario == "sweep":
        return _SWEEP_S
    if scenario in _INTERRUPTED:
        return _DISTURBANCE_S[1] + _RESTART_S
    pulse = pulses.get(channel, 0.0) / 1000 if channel else 0.0
    return min(_COMMAND_S + pulse + 0.1, _MAX_DURATION_S)


def _channel(scenario: str) -> str | None:
    if scenario in _CHANNELS:
        return scenario
    return "door" if scenario in (*_INTERRUPTED, "handover_command") else None


def _parameters(design: dict, settings: dict, corner: str) -> dict:
    parts = {part["ref"]: part for part in design["components"]}
    sign = {"nominal": 0, "low": 1, "high": -1}[corner]
    delta_c = abs(settings["temperature_c"] - 25)
    drift = PARTS["RC0402"]["temperature_coefficient"].max * delta_c
    tolerance = settings["tolerance_pct"] / 100 + drift
    values = {ref: _value(part["value"]) for ref, part in parts.items() if re.fullmatch(r"[RCL]\d+", ref)}
    supervised = "U7" in parts
    for ref, weakening in _WEAKENING.items():
        # A wider-than-stock tolerance study adds the requested excess to
        # both resistor grades; the precision pair starts at 0.1%, not 1%.
        spread = tolerance
        if supervised and ref in ("R10", "R11"):
            study = settings["tolerance_pct"]
            spread = ((min(study, 1) * 0.1 + max(study - 1, 0)) / 100
                      + PARTS["RT0402"]["temperature_coefficient"].max * delta_c)
        if supervised and ref in ("R12", "R13"):
            # Pair the latest trip (small top, large parallel bottom) with
            # the least hold-up. The historical PR1 divider did the reverse.
            weakening = -weakening
        values[ref] *= 1 + sign * weakening * spread
    if supervised:
        for ref in ("R14", "R15"):
            values[ref] *= 1 + sign * tolerance
    ceramic, input_ceramic = _assumed("ceramic_bias_derating", corner), _assumed("input_ceramic_bias_derating", corner)
    output_c = (values["C16"] + values["C17"]) * ceramic
    rail_c = values["C25"] * ceramic
    if supervised:
        output_c = sum(values[ref] * getattr(BULK_STORAGE[ref], corner) for ref in ("C16", "C17"))
        rail_c = values["C25"] * getattr(BULK_STORAGE["C25"], corner)
    relay, buck, mux, ldo, mcu = (PARTS[key] for key in ("AQY212S", "LMR36510A", "TPS2116", "AP2112K-3.3", "ESP32-MINI-1"))
    supervisor, quasi_static = PARTS["TLV803EA29"], settings["scenario"] == "sweep"
    regulation = {"nominal": 0.0, "low": buck["output_regulation"].min, "high": buck["output_regulation"].max}[corner]
    thermal_voltage = 0.025852
    slope = (relay["led_forward_voltage_50ma"].typ - relay["led_forward_voltage_5ma"].typ) / math.log(10)
    shift = relay["led_forward_voltage_50ma"].max - relay["led_forward_voltage_50ma"].typ if corner == "low" else 0.0
    off_current = _corner(relay["led_turn_off_current"], corner, weak="max")
    on_current = relay["led_turn_off_current"].min * 1.05 if corner == "high" else _corner(relay["led_operate_current"], corner)
    return {
        "r": values,
        "source_r": _assumed("accessory_source_resistance", corner),
        "fuse_r": 1e9 if settings["fault"] == "open_fuse" else PARTS["0466.750NR"]["cold_resistance"].typ,
        "input_c": (values["C10"] + values["C18"]) * input_ceramic,
        "uvlo_rise": _corner(buck["uvlo_rising"], corner), "uvlo_fall": _corner(buck["uvlo_falling"], corner),
        "reference": _corner(buck["feedback_voltage"], corner, weak="min") * (1 + regulation),
        "soft_start": _corner(buck["soft_start_time"], corner),
        "current_limit": _corner(buck["current_limit"], corner, weak="min"),
        "duty": buck["maximum_duty"].typ, "quiescent": _corner(buck["quiescent_current"], corner),
        "efficiency": _assumed("buck_efficiency", corner), "loop_r": _assumed("buck_current_loop_gain", corner),
        "kp": _assumed("buck_proportional_gain", corner), "ki": _assumed("buck_integral_gain", corner),
        "inductance": values["L1"] * (1 - sign * PARTS["SRP7028A-220M"]["inductance_tolerance"].typ),
        "inductor_r": _corner(PARTS["SRP7028A-220M"]["dc_resistance"], corner),
        "output_c": output_c + values["C19" if supervised else "C13"] * ceramic,
        "mux_reference": _corner(mux["priority_reference"], corner),
        "mux_hysteresis": _assumed("mux_priority_hysteresis", corner),
        "mux_r": _corner(mux["on_resistance"], corner), "mux_soft_start": mux["soft_start_time"].typ,
        "mux_switchover": mux["switchover_time"].typ, "mux_blocking": mux["reverse_blocking_threshold"].typ,
        "mux_valid": mux["input_voltage"].min,
        "mux_c": values["C15"] * ceramic,
        "rail_c": rail_c + (values["C26"] + values["C22"] + values["C23"]) * ceramic,
        "bridge_current": _corner(PARTS["CP2102N"]["supply_current"], corner),
        "load": settings["load_ma"] / 1000,
        "ldo_v": _corner(ldo["output_voltage"], corner, weak="min"),
        "ldo_r": _corner(ldo["dropout_600ma"], corner) / ldo["output_current"].min,
        "ldo_limit": _assumed("ldo_current_limit", corner),
        "usb_r": _assumed("usb_cable_resistance", corner),
        "usb_c": values["C20"] * ceramic, "ldo_c": (values["C14"] + values["C21"]) * ceramic,
        "brownout": _corner(mcu["brownout_threshold"], corner),
        "enable_low": mcu["enable_low"].max, "enable_high": mcu["enable_high_ratio"].min,
        "boot": 1e-3 if quasi_static else _assumed("boot_delay", corner),
        "supervisor_v": _corner(supervisor["threshold"], corner),
        "supervisor_hysteresis": _corner(supervisor["hysteresis"], corner),
        "supervisor_delay": 1e-3 if quasi_static else _corner(supervisor["release_delay"], corner),
        "supervisor_valid": supervisor["power_on_reset_voltage"].max,
        "supervisor_r": supervisor["output_low_resistance"].max,
        "feed_r": getattr(ROUTED_FEED, corner) if supervised else _assumed("rail_trace_resistance", corner),
        **_priority_parameters(values, corner, supervised),
        "enable_c": values["C24"] * ceramic,
        "gpio_r": _assumed("gpio_output_resistance", corner),
        "led_n": slope / thermal_voltage,
        "led_is": 5e-3 / math.exp((relay["led_forward_voltage_5ma"].typ + shift) / slope),
        "led_on": on_current, "led_off": min(off_current, on_current * 0.95),
        "contact_r": _corner(relay["on_resistance"], corner), "leak_r": relay["load_voltage"].max / relay["off_leakage"].max,
        "turn_on": _corner(relay["turn_on_time"], corner), "turn_off": _corner(relay["turn_off_time"], corner),
        "fixture_v": _assumed("fixture_voltage", corner), "fixture_r": _assumed("fixture_resistance", corner),
        "tvs_bv": PARTS["SMAJ33A"]["breakdown_voltage"].min, "tvs_r": _assumed("tvs_dynamic_resistance", corner),
    }


def _pwl(points: list[tuple[float, float]]) -> str:
    return "PWL(" + " ".join(f"{time:.9g} {level:.9g}" for time, level in points) + ")"


def _step(start: float, end: float, level: float, stop: float) -> list[tuple[float, float]]:
    """Return a pulse from start to end, or a step when end is beyond the run."""
    points = [(0.0, 0.0), (start + _EDGE_S, level)] if start <= 0 else [(0.0, 0.0), (start, 0.0), (start + _EDGE_S, level)]
    if end < stop:
        points += [(end, level), (end + _EDGE_S, 0.0)]
    return [*points, (stop + 1, points[-1][1])]


def _smooth_min(first: str, second: str) -> str:
    """Differentiable minimum; hard clamps make the solver chatter near dropout."""
    return f"(0.5*(({first}) + ({second}) - sqrt((({first}) - ({second}))^2 + 1e-4)))"


def _smooth_max(first: str, second: str) -> str:
    return f"(0.5*(({first}) + ({second}) + sqrt((({first}) - ({second}))^2 + 1e-4)))"


def _schmitt(name: str, expression: str, low: float, high: float) -> list[str]:
    """Smooth hysteretic state node in 0..1 that rises above high and falls below low."""
    centre, half = (low + high) / 2, max(high - low, HYSTERESIS_FLOOR_V) / 2
    return [
        f"C_{name} {name} 0 1n",
        (f"B_{name} 0 {name} I = {1e-9 / _STATE_TAU_S:.9g}*(0.5*(1 + tanh({8 / half:.9g}*(({expression}) - {centre:.9g}"
        f" + {half:.9g}*(2*v({name}) - 1)))) - v({name}))"),
        f"R_{name} {name} 0 1g",
    ]


def _priority_parameters(values: dict, corner: str, supervised: bool) -> dict:
    if not supervised:
        return {"priority_c": values["C19"] * _assumed("ceramic_bias_derating", corner)}
    sense = PARTS["TPS3808G01"]
    return {
        "feedforward_c": values["C27"] * getattr(FEEDFORWARD, corner),
        "bank_c": values["C28"] * getattr(BULK_STORAGE["C28"], corner),
        "sense_threshold": _corner(sense["threshold"], corner, weak="min"),
        "sense_hysteresis": sense["hysteresis"].typ,
        "sense_release": _corner(sense["release_delay"], corner),
        "sense_assert": sense["assert_delay"].typ,
        "shunt_threshold": _corner(PARTS["PMZ290UNE"]["threshold"], corner),
    }


def _priority_lines(p: dict) -> list[str]:
    r = p["r"]
    if "priority_c" in p:
        return [f"R12 BUCK_3V3 MUX_PR1 {r['R12']:.9g}", f"R13 MUX_PR1 0 {r['R13']:.9g}",
                f"C19 MUX_PR1 0 {p['priority_c']:.9g}"]
    sense = PARTS["TPS3808G01"]
    threshold = p["sense_threshold"]
    vdd = _limit(sense["supply_voltage"].min)
    # MR is tied to VDD, CT open. A falling sense input bypasses the long
    # release timer. Only a powered USB rail switches R15 across R13.
    # Fit a level-1 switch at 2.5 V gate bias; R15 dominates its on resistance.
    shunt = PARTS["PMZ290UNE"]
    gain = 1 / (_limit(shunt["on_resistance"].typ) * (2.5 - _limit(shunt["threshold"].typ)))
    return [
        f"C27 BUCK_3V3 BUCK_FB {p['feedforward_c']:.9g}",
        f"R12 ACC_PROTECTED ACC_SENSE {r['R12']:.9g}",
        f"R13 ACC_SENSE 0 {r['R13']:.9g}",
        f"R14 BUCK_3V3 MUX_PR1 {r['R14']:.9g}",
        f"R15 SENSE_SHUNT ACC_SENSE {r['R15']:.9g}",
        "M3 SENSE_SHUNT USB_3V3 0 0 nsw",
        f".model nsw NMOS(VTO={p['shunt_threshold']:.9g} KP={gain:.9g})",
        *_schmitt("valids", "v(ACC_SENSE)", threshold, threshold * (1 + p["sense_hysteresis"])),
        *_schmitt("validv", "v(BUCK_3V3)", vdd - 0.1, vdd),
        "Cdelay delay 0 1u",
        (f"Bdelay 0 delay I = 1u*(v(valids)*v(validv)*(1-v(delay))/{p['sense_release'] / math.log(2):.9g}"
         "-(1-v(valids)*v(validv))*v(delay)/1e-5)"),
        *_schmitt("ready", "v(delay)", 0.4, 0.5),
        "Bprop readyx 0 V = v(valids)*v(validv)*v(ready)",
        "Rprop readyx pp 1k",
        f"Cprop pp 0 {p['sense_assert'] / (1000 * math.log(2)):.9g}",
        (f"Bsup7 MUX_PR1 0 I = v(MUX_PR1)*(1n+0.5*(1-tanh((v(pp)-0.5)/0.02))"
         f"/{_limit(sense['sink_resistance'].max):.9g})"),
        "Cpr MUX_PR1 0 20p",
    ]


def _supply_lines(p: dict, stimulus: dict) -> list[str]:
    r = p["r"]
    diode = PARTS["SS110"]
    return [
        f"Vacc acc_src 0 {_pwl(stimulus['accessory'])}",
        f"Racc acc_src ACC_IN {p['source_r']:.9g}",
        f"Rf1 ACC_IN ACC_FUSED {p['fuse_r']:.9g}",
        "D10 ACC_FUSED ACC_PROTECTED dschottky",
        "D11 0 ACC_PROTECTED dtvs",
        f"Cin ACC_PROTECTED 0 {p['input_c']:.9g}",
        "Rinleak ACC_PROTECTED 0 10meg",
        *_schmitt("uven", "v(ACC_PROTECTED)", p["uvlo_fall"], p["uvlo_rise"]),
        "Css ss 0 1u",
        f"Bss 0 ss I = 1u*(v(uven)*min(max((1 - v(ss))*100, -1), 1)/{p['soft_start']:.9g} - (1 - v(uven))*v(ss)*1k)",
        "Rss ss 0 1g",
        "Cea ea 0 1u",
        (f"Bea 0 ea I = 1u*({p['ki']:.9g}*({p['reference']:.9g}*v(ss) - v(BUCK_FB))*v(uven)"
        f" - 1e5*(v(ea) - min(max(v(ea), 0), {p['current_limit']:.9g})) - 1e4*(1 - v(uven))*v(ea))"),
        "Rea ea 0 1g",
        "Bic ic 0 V = " + _smooth_min(_smooth_max(
            f"v(ea) + {p['kp']:.9g}*({p['reference']:.9g}*v(ss) - v(BUCK_FB))", "0"), f"{p['current_limit']:.9g}"),
        "Bsw swi 0 V = " + _smooth_min(_smooth_max(
            f"v(BUCK_3V3) + {p['loop_r']:.9g}*(v(ic) - i(Vl1))", "0"), f"{p['duty']:.9g}*v(ACC_PROTECTED)"),
        "Bswg swi BUCK_SW I = v(swi, BUCK_SW)*(10*v(uven)^2 + 1u)",
        "Csw BUCK_SW 0 1n",
        "Dls 0 BUCK_SW dbody",
        "Dhs BUCK_SW ACC_PROTECTED dbody",
        "Vl1 BUCK_SW l1a 0",
        f"L1 l1a l1b {p['inductance']:.9g}",
        "Rl1p l1a l1b 10k",
        f"Rl1 l1b BUCK_3V3 {p['inductor_r']:.9g}",
        f"Cout BUCK_3V3 coutx {p['output_c']:.9g}",
        "Resr coutx 0 5m",
        f"R10 BUCK_3V3 BUCK_FB {r['R10']:.9g}",
        f"R11 BUCK_FB 0 {r['R11']:.9g}",
        *_priority_lines(p),
        "Vbuckin ACC_PROTECTED buckin 0",
        "Bin buckin 0 I = v(uven)*" + _smooth_max("v(swi)*i(Vl1)", "0")
        + f"/({p['efficiency']:.9g}*" + _smooth_max("v(ACC_PROTECTED)", "1") + f") + {p['quiescent']:.9g}*v(uven)",
        (f".model dschottky D(Is={diode['saturation_current'].typ:.9g} N={diode['emission_coefficient'].typ:.9g}"
        f" Rs={diode['series_resistance'].typ:.9g} BV={diode['reverse_voltage'].max:.9g})"),
        f".model dtvs D(Is=1e-12 N=1 BV={p['tvs_bv']:.9g} IBV=1m Rs={p['tvs_r']:.9g})",
        ".model dbody D(Is=1e-9 N=1 Rs=0.05 Cjo=100p)",
    ]


def _mux_lines(p: dict, stimulus: dict) -> list[str]:
    r = p["r"]
    gate = "min(max(({}) * 2.5, 0), 1)"
    blocked = "0.5*(1 + tanh((v({}, muxo) + " + f"{p['mux_blocking']:.9g})/0.005))"
    conduct = "I = v({0}, muxo)/" + f"{p['mux_r']:.9g}" + "*v(mss)^3*{1}*{2}"
    # Buffer the decision node: loading its 1 nF state capacitor with the
    # delay network otherwise changes the comparator dynamics. An exponential
    # traverses the nonconducting 0.6–0.4 band in RC * ln(1.5).
    delay = ["Esel selbuf 0 sel 0 1", "Rseld selbuf seld 1k",
             f"Cseld seld 0 {p['mux_switchover'] / (1e3 * math.log(1.5)):.9g}"]
    if "priority_c" in p:
        delay = ["Rseld sel seld 1k", f"Cseld seld 0 {p['mux_switchover'] / 1e3:.9g}"]
    # Separate branch at the mux output: 28.4 mΩ extracted copper plus
    # an assumed 1.6 mΩ ceramic ESR.
    bank = [f"C28 bank 0 {p['bank_c']:.9g}", "Rbank bank muxo 0.03"] if "bank_c" in p else []
    return [
        *_schmitt("sel", "v(MUX_PR1)", p["mux_reference"] - p["mux_hysteresis"], p["mux_reference"]),
        *delay,
        "Cmss mss 0 1u",
        ("Bvalid valid 0 V = 0.5*(1 + tanh((v(sel)*v(BUCK_3V3) + (1 - v(sel))*v(USB_3V3)"
        f" - {p['mux_valid']:.9g})/0.05))"),
        f"Bmss 0 mss I = 1u*(v(valid)*(1 - v(mss))/{p['mux_soft_start']:.9g} - (1 - v(valid))*v(mss)/1e-5)",
        "Rmss mss 0 1g",
        "Vmux1 BUCK_3V3 mux1 0",
        "Vmux2 USB_3V3 mux2 0",
        "Bm1 mux1 muxo " + conduct.format("mux1", gate.format("v(seld) - 0.6"), blocked.format("mux1")),
        "Bm2 mux2 muxo " + conduct.format("mux2", gate.format("0.4 - v(seld)"), blocked.format("mux2")),
        f"Cmuxo muxo 0 {p['mux_c']:.9g}",
        *bank,
        "Rmuxo muxo 0 1meg",
        f"Rfeed muxo 3V3 {p['feed_r']:.9g}",
        f"Crail 3V3 0 {p['rail_c']:.9g}",
        "Vload 3V3 loadx 0",
        "Rloadx loadx 0 100k",
        f"Bload loadx 0 I = ({p['load']:.9g} + {p['bridge_current']:.9g})*0.5*(1 + tanh((v(loadx) - 1.8)/0.2))",
        f"Vusb usb_src 0 {_pwl(stimulus['usb'])}",
        f"Rusb usb_src USB_5V {p['usb_r']:.9g}",
        f"C20 USB_5V 0 {p['usb_c']:.9g}",
        f"R22 USB_5V USB_VBUS_SENSE {r['R22']:.9g}",
        f"R23 USB_VBUS_SENSE 0 {r['R23']:.9g}",
        "Vldo USB_5V ldoin 0",
        (f"Bldo ldoin USB_3V3 I = min(min(max(50*({p['ldo_v']:.9g} - v(USB_3V3)), 0), {p['ldo_limit']:.9g}),"
        f" max(v(ldoin, USB_3V3), 0)/{p['ldo_r']:.9g})"),
        f"Cldo USB_3V3 0 {p['ldo_c']:.9g}",
        "Rldo USB_3V3 0 1meg",
    ]


def _controller_lines(p: dict, stimulus: dict) -> list[str]:
    r = p["r"]
    return [
        *_schmitt("bodq", "v(3V3)", p["brownout"], p["brownout"] + 0.1),
        # Normalised so EN releases above enable_high x VDD and resets below enable_low.
        *_schmitt("enq", f"(v(EN) - {p['enable_low']:.9g})/max({p['enable_high']:.9g}*v(3V3) - {p['enable_low']:.9g}, 0.1)", 0.0, 1.0),
        *_schmitt("svq", "v(3V3)", p["supervisor_v"], p["supervisor_v"] * (1 + p["supervisor_hysteresis"])),
        "Csvt svt 0 1u",
        f"Bsvt 0 svt I = 1u*(v(svq)*(1 - v(svt))/{p['supervisor_delay'] / _RISE_FACTOR:.9g} - (1 - v(svq))*v(svt)/2e-5)",
        "Rsvt svt 0 1g",
        *_schmitt("svr", "v(svt)*v(svq)", 0.45, _RISE_THRESHOLD),
        (f"Bsup EN 0 I = v(EN)*((1 - v(svr))*0.5*(1 + tanh((v(3V3) - {p['supervisor_valid']:.9g})/0.05))"
        f"/{p['supervisor_r']:.9g} + 1n)"),
        f"Vcrash crash 0 {_pwl(stimulus['crash'])}",
        "Balive alive 0 V = v(bodq)*v(enq)*(1 - v(crash))",
        "Cbootc bootc 0 1u",
        f"Bboot 0 bootc I = 1u*(v(alive)*(1 - v(bootc))/{p['boot'] / _RISE_FACTOR:.9g} - (1 - v(alive))*v(bootc)/2e-5)",
        "Rbootc bootc 0 1g",
        *_schmitt("run", "v(bootc)*v(alive)", 0.45, _RISE_THRESHOLD),
        "Ckill killed 0 1u",
        "Bkill 0 killed I = 1m*(1 - v(killed))*(1 - v(run))*v(armed)",
        "Rkill killed 0 1e12",
        f"Varmed armed 0 {_pwl(stimulus['armed'])}",
        f"R27 3V3 EN {r['R27']:.9g}",
        f"C24 EN 0 {p['enable_c']:.9g}",
        f"Vbtn btn 0 {_pwl(stimulus['button'])}",
        "Bbtn EN 0 I = v(EN)*(10*v(btn) + 1n)",
        f"R28 3V3 BOOT {r['R28']:.9g}",
        "Cboot0 BOOT 0 10p",
    ]


def _output_lines(p: dict, stimulus: dict, name: str, open_led: bool,
                  pad: list[tuple[float, int | str]] | None = None) -> list[str]:
    led, contact = f"{name.upper()}_LED", name.upper()
    on_tau, off_tau = p["turn_on"] / math.log(2), p["turn_off"] / math.log(2)
    # The panel loop has a single reference, so it carries no return current.
    # A gigaohm leaves its common mode ill-conditioned during overlapping closures.
    panel_reference = "1k" if "sense_threshold" in p else "1g"
    driver = [
        f"Vcmd_{name} cmd_{name} 0 {_pwl(stimulus[name])}",
        f"Bdrv_{name} drv_{name} 0 V = v(cmd_{name})*v(run)*(1 - v(killed))",
        f"Bg_{name} 3V3 gpio_{name} I = v(3V3, gpio_{name})*(v(drv_{name})/{p['gpio_r']:.9g} + 1n)",
    ] if pad is None else _pad_driver(p, name, pad)
    return [
        *driver,
        f"Rs_{name} gpio_{name} {led} {p['r'][_SERIES[name]]:.9g}",
        f"Rpd_{name} gpio_{name} 0 {p['r'][_PULLDOWN[name]]:.9g}",
        f"Vled_{name} {led} lk_{name} 0",
        f"Rk_{name} lk_{name} 0 1g" if open_led else f"Dk_{name} lk_{name} 0 dled",
        *_schmitt(f"lit_{name}", f"i(Vled_{name})*1k", p["led_off"] * 1e3, p["led_on"] * 1e3),
        f"Cph_{name} ph_{name} 0 1u",
        (f"Bph_{name} 0 ph_{name} I = 1u*(v(lit_{name}) - v(ph_{name}))*(v(lit_{name})/{on_tau:.9g}"
        f" + (1 - v(lit_{name}))/{off_tau:.9g})"),
        f"Rph_{name} ph_{name} 0 1g",
        (f"Bk_{name} {contact}_A {contact}_B I = v({contact}_A, {contact}_B)*(0.5*(1 + tanh(20*(v(ph_{name}) - 0.5)))"
        f"/{p['contact_r']:.9g} + {1 / p['leak_r']:.9g})"),
        f"Vp_{name} pa_{name} pb_{name} {p['fixture_v']:.9g}",
        f"Rp_{name} pa_{name} {contact}_A {p['fixture_r']:.9g}",
        f"Vloop_{name} {contact}_B pb_{name} 0",
        f"Rflt_{name} pb_{name} 0 {panel_reference}",
    ]


def _pad_driver(p: dict, name: str, pad: list[tuple[float, int | str]]) -> list[str]:
    """Observed pad states supersede the behavioral MCU, including after a reset."""
    lines = []
    for side, active, rail in (("hi", 1, "3V3"), ("lo", 0, "0")):
        node = f"{side}_{name}"
        level = int(pad[0][1] == active)
        points = [f"0 {level}"]
        for t, state in pad[1:]:
            new = int(state == active)
            if new != level:
                # A 1 ns numerical edge starts at the observation, never before it.
                points.extend((f"{t:.16g} {level}", f"{t + 1e-9:.16g} {new}"))
                level = new
        waveform = f"PWL({' '.join(points)})" if len(points) > 1 else str(level)
        lines.append(f"V{node} {node} 0 {waveform}")
        lines.append(f"B{node} {rail} gpio_{name} I = v({rail},gpio_{name})*v({node})/{p['gpio_r']:.9g}")
    return lines


def _drive_points(intervals: list[tuple[float, float]], stop: float) -> list[tuple[float, float]]:
    points = [(0.0, 0.0)]
    for start, end in intervals:
        points.extend(_step(start, end, 1.0, stop)[1:-1])
    return [*points, (stop + 1, points[-1][1])]


def _stimulus(settings: dict, pulses: dict[str, float], stop: float, *, drive: Drive | None = None) -> dict:
    scenario, channel = settings["scenario"], _channel(settings["scenario"])
    idle = [(0.0, 0.0), (stop + 1, 0.0)]
    accessory = _step(0.0, math.inf, settings["voltage"], stop)
    if scenario == "usb":
        accessory = idle
    elif scenario == "brownout":
        start, end = _DISTURBANCE_S
        accessory = [*_step(0.0, start, settings["voltage"], stop)[:-1], (end, 0.0), (end + _EDGE_S, settings["voltage"]),
                     (stop + 1, settings["voltage"])]
    elif scenario in ("decay", "handover", "handover_command"):
        fall = ASSUMPTIONS["accessory_decay_time"].nominal if scenario == "decay" else _EDGE_S
        accessory = [(0.0, 0.0), (_EDGE_S, settings["voltage"]), (_DISTURBANCE_S[0], settings["voltage"]),
                     (_DISTURBANCE_S[0] + fall, 0.0), (stop + 1, 0.0)]
    elif scenario == "sweep":
        accessory = [(0.0, 0.0), (stop, settings["voltage"]), (stop + 1, settings["voltage"])]
    stimulus = {
        "accessory": accessory,
        "usb": _step(0.0, math.inf, settings["usb_voltage"], stop) if scenario in USB_SCENARIOS else idle,
        "button": _step(_DISTURBANCE_S[0], _RESET_END_S, 1.0, stop) if scenario == "reset" else idle,
        "crash": _step(_DISTURBANCE_S[0], _DISTURBANCE_S[0] + _CRASH_S, 1.0, stop) if scenario == "crash" else idle,
        "armed": _step(_COMMAND_S, math.inf, 1.0, stop),
    }
    for name in _CHANNELS:
        if drive is None:
            width = pulses.get(name, 0.0) / 1000 if name == channel else 0.0
            stimulus[name] = _step(_COMMAND_S, _COMMAND_S + width, 1.0, stop) if width > 2 * _EDGE_S else idle
        elif drive.intervals.get(name):
            stimulus[name] = _drive_points(drive.intervals[name], stop)
        else:
            stimulus[name] = idle
    return stimulus


def _validate_drive(settings: dict, drive: Drive | None) -> None:
    if drive is None:
        return
    scenario = settings["scenario"]
    if scenario not in _CHANNELS or settings["fault"] != "none":
        raise ValueError("A drive requires a door, light or lock scenario and fault none.")
    if set(drive.intervals) != set(_CHANNELS):
        raise ValueError("Drive intervals must list all three channels.")
    scenario_intervals = drive.intervals[scenario]
    if len(scenario_intervals) != 1:
        raise ValueError("The scenario channel requires exactly one interval.")
    width = drive.pulse_ms.get(scenario)
    start, end = scenario_intervals[0]
    if width is None or not math.isclose(width, (end - start) * 1000, rel_tol=1e-12, abs_tol=1e-9):
        raise ValueError("The scenario pulse width does not match its interval.")
    for channel, intervals in drive.intervals.items():
        previous_end = None
        for start, end in intervals:
            if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start:
                raise ValueError(f"{channel} intervals must have finite, ordered non-negative times.")
            if previous_end is not None and start <= previous_end:
                raise ValueError(f"{channel} intervals must be strictly ordered and disjoint.")
            if end - start <= _EDGE_S:
                raise ValueError(f"{channel} pulse is too short for the fixed edge.")
            if previous_end is not None and start - previous_end <= _EDGE_S:
                raise ValueError(f"{channel} gap is too short for the fixed edge.")
            if end + DRIVE_LEAD_OUT_S > _MAX_DURATION_S:
                raise ValueError(f"{channel} interval exceeds the observation budget.")
            previous_end = end
    stop = _drive_stop(scenario, drive)
    for channel, intervals in drive.intervals.items():
        serialized = _pwl(_drive_points(intervals, stop))[4:-1].split()
        times = [float(value) for value in serialized[::2]]
        if any(first >= second for first, second in itertools.pairwise(times)):
            raise ValueError(f"{channel} PWL times must be strictly increasing after formatting.")


def _drive_stop(scenario: str, drive: Drive) -> float:
    last_edge = max((end for intervals in drive.intervals.values() for _, end in intervals), default=0.0)
    return min(max(_duration(scenario, scenario, drive.pulse_ms), last_edge + DRIVE_LEAD_OUT_S), _MAX_DURATION_S)


def netlist(design: dict, settings: dict, pulses: dict[str, float], corner: str, *,
            drive: Drive | None = None, parameters: dict | None = None) -> tuple[str, float]:
    """Return the ngspice deck and its stop time in seconds for one corner."""
    _validate_drive(settings, drive)
    channel = _channel(settings["scenario"])
    stop = _duration(settings["scenario"], channel, pulses) if drive is None else _drive_stop(settings["scenario"], drive)
    p = _parameters(design, settings, corner) if parameters is None else parameters
    stimulus = _stimulus(settings, pulses, stop, drive=drive)
    return _deck(settings, p, stimulus, stop), stop


def _deck(settings: dict, p: dict, stimulus: dict, stop: float, pads: dict | None = None) -> str:
    channel = _channel(settings["scenario"])
    lines = ["Trace garage controller", *_supply_lines(p, stimulus), *_mux_lines(p, stimulus),
             *_controller_lines(p, stimulus)]
    for name in _CHANNELS:
        lines += _output_lines(p, stimulus, name, settings["fault"] == "open_led" and name == channel,
                               pads[str(PINS[name])] if pads is not None else None)
    step = _SWEEP_STEP_S if settings["scenario"] == "sweep" else 5e-4
    precision = 16 if pads is not None or "feedforward_c" in p else 9
    # The loose historical tolerance can stall the USB-only operating
    # point before accessory insertion, or introduce mV-scale rail errors.
    reltol = "1e-5" if "feedforward_c" in p else "1e-3"
    lines += [
        f".model dled D(Is={p['led_is']:.9g} N={p['led_n']:.9g})",
        f".options reltol={reltol} abstol=1e-9 vntol=1e-6 chgtol=1e-14 itl4=50 {_INTEGRATION[0]}",
        ".control", "set noaskquit", "set wr_singlescale", "set wr_vecnames", f"set numdgt={precision}", "version",
        f"tran {step / 10:.9g} {stop:.{precision}g} 0 {step:.9g} uic",
        "wrdata out.txt " + " ".join(_VECTORS), "quit", ".endc", ".end",
    ]
    return "\n".join(lines) + "\n"


def solve_pads(design: dict, settings: dict, corner: str, events: list[dict], stop: float) -> dict:
    """Solve a bounded full pad history with the scenario's actual power sources."""
    settings = GarageSettings.model_validate(settings).model_dump()
    if (corner not in CORNERS or settings["scenario"] in ("sweep", "crash") or settings["fault"] != "none"
            or type(stop) not in (float, int) or not 0 < stop <= _MAX_DURATION_S
            or not isinstance(events, list) or len(events) > 4096):
        raise ValueError("Unsupported pad scenario, corner or observation budget.")
    pads = {str(pin): [] for pin in PINS.values()}
    previous = 0
    for event in events:
        if not isinstance(event, dict) or event.keys() != {"pin", "time_s", "level"}:
            raise ValueError("Invalid pad event.")
        pin, t, level = event["pin"], event["time_s"], event["level"]
        if (not isinstance(pin, str) or pin not in pads or type(t) not in (int, float)
                or not previous <= t <= stop or not (level == "Z" or type(level) is int and level in (0, 1))):
            raise ValueError("Invalid pad level, time or pin.")
        history = pads[pin]
        if (not history and t != 0) or (history and t - history[-1][0] <= 1e-9):
            raise ValueError("Missing initial pad state or unresolved transitions.")
        history.append((t, level))
        previous = t
    if not all(pads.values()):
        raise ValueError("Every relay pad needs an initial state.")
    p = _parameters(design, settings, corner)
    deck = _deck(settings, p, _stimulus(settings, {}, stop), stop, pads)
    return _solve_robustly(deck, stop, time.monotonic() + _TIMEOUT_S)



class _Solution(dict):
    """Raw vectors with metadata from the same ngspice invocation."""

    version: str = "unknown"
    method: str = "unknown"


def solve(deck: str, stop: float, timeout: float = _TIMEOUT_S) -> dict[str, list[float]]:
    """Run one deck in a throwaway directory and return its vectors by name."""
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout < math.inf:
        raise LabUnavailable("invalid solver time limit")
    cpu_s = max(1, math.ceil(timeout))
    executable = shutil.which("ngspice")
    if executable is None:
        raise LabUnavailable("ngspice is not installed")
    try:
        with tempfile.TemporaryDirectory() as directory:
            diagnostic_path = Path(directory, "diagnostic.log")
            with diagnostic_path.open("wb") as diagnostic:
                result = subprocess.run(
                    [
                        sys.executable, "-I", "-S", "-c", _LIMITED_EXEC,
                        str(cpu_s), str(_MAX_OUTPUT_BYTES + 1), executable, "-n", "-b",
                    ],
                    input=deck,
                    text=True,
                    stdout=diagnostic,
                    stderr=subprocess.STDOUT,
                    timeout=timeout,
                    check=False,
                    cwd=directory,
                    env={"HOME": directory, "LC_ALL": "C", "PATH": os.defpath},
                )
            if result.returncode != 0:
                raise LabUnavailable("ngspice failed or timed out")
            if diagnostic_path.exists() and diagnostic_path.stat().st_size > _MAX_DIAGNOSTIC_BYTES:
                raise LabUnavailable("ngspice failed or timed out")
            diagnostics = (
                diagnostic_path.read_text(encoding="utf-8", errors="replace")
                if diagnostic_path.exists()
                else ""
            )
            output = Path(directory, "out.txt")
            if output.exists() and output.stat().st_size > _MAX_OUTPUT_BYTES:
                raise LabUnavailable("ngspice failed or timed out")
            rows = output.read_text(encoding="ascii").splitlines() if output.exists() else []
    except (OSError, UnicodeError, subprocess.SubprocessError) as error:
        raise LabUnavailable("ngspice failed or timed out") from error
    if re.search(r"(?i)aborted|timestep too small|\berror\b", diagnostics):
        raise LabUnavailable("ngspice did not complete the transient")
    if not rows or [name.lower() for name in rows[0].split()] != ["time", *(name.lower() for name in _VECTORS)]:
        raise LabUnavailable("ngspice returned unexpected vectors")
    try:
        table = [[float(cell) for cell in row.split()] for row in rows[1:]]
    except ValueError as error:
        raise LabUnavailable("ngspice returned malformed data") from error
    width = len(_VECTORS) + 1
    if len(table) < 10 or any(len(row) != width or not all(map(math.isfinite, row)) for row in table):
        raise LabUnavailable("ngspice returned incomplete data")
    if any(later[0] <= earlier[0] for earlier, later in itertools.pairwise(table)):
        raise LabUnavailable("ngspice returned a non-monotonic time axis")
    tran = re.search(r"(?im)^\s*tran\s+\S+\s+\S+\s+\S+\s+(\S+)", deck)
    try:
        max_step = float(tran.group(1)) if tran else 0
    except ValueError as error:
        raise LabUnavailable("deck has an invalid maximum time step") from error
    if not math.isfinite(max_step) or max_step <= 0:
        raise LabUnavailable("deck has no valid maximum time step")
    if not 0 <= table[0][0] <= max_step * 1.01 or not math.isclose(table[-1][0], stop, rel_tol=1e-6):
        raise LabUnavailable("ngspice did not cover the whole run")
    if any(later[0] - earlier[0] > max_step * 1.01 for earlier, later in itertools.pairwise(table)):
        raise LabUnavailable("ngspice returned a time gap exceeding the maximum step")
    columns = list(zip(*table, strict=True))
    data = _Solution({"time": list(columns[0]),
                      **{name: list(column) for name, column in zip(_VECTORS, columns[1:], strict=True)}})
    version = re.search(r"(?im)^\*\*\s+(ngspice-\S+)\s*:", diagnostics)
    data.version = version.group(1) if version else "unknown"
    return data



def _solve_robustly(deck: str, stop: float, deadline: float) -> dict[str, list[float]]:
    """Retry a stalled or aborted run with the next integration method while the time budget lasts."""
    for attempt, method in enumerate(_INTEGRATION):
        remaining = deadline - time.monotonic()
        if remaining < 1:
            raise LabUnavailable("the simulation time budget is exhausted")
        try:
            data = solve(deck.replace(_INTEGRATION[0], method), stop, min(_TIMEOUT_S, remaining))
            if not isinstance(data, _Solution):
                data = _Solution(data)
            data.method = method
            return data
        except LabUnavailable:
            if attempt == len(_INTEGRATION) - 1:
                raise
    raise LabUnavailable("no integration method configured")


def _crossings(time: list[float], values: list[float], threshold: float) -> list[tuple[float, bool]]:
    """Return interpolated (time, rising) crossings of a threshold."""
    found = []
    for index in range(1, len(values)):
        before, after = values[index - 1] - threshold, values[index] - threshold
        if (before < 0) != (after < 0):
            fraction = before / (before - after)
            found.append((time[index - 1] + fraction * (time[index] - time[index - 1]), after >= 0))
    return found


def _intervals(time: list[float], values: list[float], threshold: float) -> list[tuple[float, float]]:
    """Return the spans during which the values are above the threshold."""
    spans, start = [], time[0] if values[0] >= threshold else None
    for moment, rising in _crossings(time, values, threshold):
        if rising:
            start = moment
        elif start is not None:
            spans.append((start, moment))
            start = None
    if start is not None:
        spans.append((start, time[-1]))
    return spans


def _at(time: list[float], values: list[float], moment: float) -> float:
    for index in range(1, len(time)):
        if time[index] >= moment:
            fraction = (moment - time[index - 1]) / (time[index] - time[index - 1])
            return values[index - 1] + fraction * (values[index] - values[index - 1])
    return values[-1]


class _Run:
    """One corner's solution with the derived states the checks share."""

    def __init__(self, corner: str, data: dict[str, list[float]], p: dict):
        self.corner, self.data, self.p, self.time = corner, data, p, data["time"]
        self.closed = p["fixture_v"] / (p["fixture_r"] + p["contact_r"]) / 2

    def spans(self, vector: str, threshold: float) -> list[tuple[float, float]]:
        return _intervals(self.time, self.data[vector], threshold)

    def running(self) -> list[tuple[float, float]]:
        return self.spans("v(run)", 0.5)

    def contact(self, name: str) -> list[tuple[float, float]]:
        return self.spans(f"i(Vloop_{name})", self.closed)

    def driven(self, name: str) -> list[tuple[float, float]]:
        return self.spans(f"v(gpio_{name})", 1.0)

    def peak(self, vector: str) -> float:
        return max(self.data[vector])


def _result(name: str, failures: list[str], passed: str) -> dict:
    return {"name": name, "status": "fail" if failures else "pass", "detail": "; ".join(failures)[:900] or passed}


def _expects_power(settings: dict) -> bool:
    return settings["scenario"] != "decay" and (
        settings["fault"] != "open_fuse" or settings["scenario"] in USB_SCENARIOS)



def _check_rail(runs: list[_Run], settings: dict) -> dict:
    supply, latency = PARTS["ESP32-MINI-1"]["supply_voltage"], ASSUMPTIONS["reset_latency_limit"].nominal
    minimum, maximum = _limit(supply.min), _limit(supply.max)
    failures, lowest, highest, exposure = [], math.inf, -math.inf, 0.0
    for run in runs:
        rail, running = run.data["v(3V3)"], run.data["v(run)"]
        if _expects_power(settings) != (running[-1] > 0.5):
            failures.append(f"{run.corner}: MCU {'is not' if _expects_power(settings) else 'is'} running at the end")
        active = [value for value, state in zip(rail, running, strict=True) if state > 0.5]
        if active:
            lowest, highest = min(lowest, *active), max(highest, *active)
        low_spans = _intervals(run.time, [-value for value in rail], math.nextafter(-minimum, math.inf))
        falls = [moment for moment, rising in _crossings(run.time, rail, minimum) if not rising]
        for low_start, low_end in low_spans:
            for run_start, run_end in _intervals(run.time, running, math.nextafter(0.5, math.inf)):
                start, end = max(low_start, run_start), min(low_end, run_end)
                if start >= end:
                    continue
                exposure = max(exposure, end - start)
                collapse = any(math.isclose(start, fall, abs_tol=1e-12) for fall in falls)
                collapse = collapse and _at(run.time, running, start) > 0.5
                if not collapse or end - start > latency:
                    failures.append(f"{run.corner}: MCU ran below {minimum} V for {(end - start) * 1e3:.2f} ms from"
                                    f" {start * 1e3:.1f} ms without an allowed collapse")
        if run.peak("v(3V3)") > maximum:
            failures.append(f"{run.corner}: 3V3 peaks at {run.peak('v(3V3)'):.3f} V above {maximum} V")
    if lowest == math.inf:
        passed = "No supply and the MCU never runs"
    else:
        passed = (f"3V3 is {lowest:.3f} to {highest:.3f} V while the MCU runs; it runs below {minimum} V for at most"
                  f" {exposure * 1e3:.2f} ms as the supply collapses (limit {latency * 1e3:g} ms)")
    if failures:
        observed = f"{lowest:.3f} V" if lowest != math.inf else "not observed"
        failures.insert(0, f"lowest running voltage {observed}; longest exposure {exposure * 1e3:.2f} ms")
    return _result("Supply rail", failures, f"{passed}; limits {minimum} to {maximum} V ({supply.source}).")


def _check_inactive(runs: list[_Run], settings: dict, pulses: dict[str, float]) -> dict:
    relay = PARTS["AQY212S"]
    limit, release = _limit(relay["led_turn_off_current"].min), _limit(relay["turn_off_time"].max) + 5e-4
    turn_on = _limit(relay["turn_on_time"].max)
    channel, failures, worst = _channel(settings["scenario"]), [], 0.0
    command_end = _COMMAND_S + pulses.get(channel, 0.0) / 1000 if channel else 0.0
    for run in runs:
        halted = [(start, end) for start, end in _intervals(run.time, [1 - v for v in run.data["v(run)"]], 0.5)]
        for name in _CHANNELS:
            current = run.data[f"i(Vled_{name})"]
            for index, moment in enumerate(run.time):
                allowed = name == channel and _COMMAND_S - 1e-4 <= moment <= command_end + 1e-4
                stopped = any(start + 1e-4 <= moment <= end for start, end in halted)
                if not allowed or stopped:
                    worst = max(worst, current[index])
            for start, end in run.contact(name):
                if name != channel or start < _COMMAND_S - 1e-4 or end > command_end + release + turn_on:
                    failures.append(f"{run.corner}: {name} contact closed from {start * 1e3:.2f} to {end * 1e3:.2f} ms")
    if worst >= limit:
        failures.append(f"idle LED current reaches {worst * 1e3:.3f} mA, not below {limit * 1e3:.1f} mA")
    return _result("Inactive outputs", failures,
                   f"Idle LED current peaks at {worst * 1e6:.2f} uA, below the {limit * 1e3:.1f} mA guaranteed turn-off"
                   f" current, and no idle contact closes ({relay['led_turn_off_current'].source}).")



def _check_sequencing(runs: list[_Run], settings: dict) -> dict:
    mcu = PARTS["ESP32-MINI-1"]
    hold, before, limit = (_limit(mcu["supply_stable_before_enable"].min), _limit(mcu["enable_low_time"].min),
                           _limit(mcu["enable_low"].max))
    minimum = _limit(mcu["supply_voltage"].min)
    failures, margin = [], math.inf
    for run in runs:
        enable = run.data["v(EN)"]
        rail = run.data["v(3V3)"]
        if rail[0] >= minimum:
            failures.append(f"{run.corner}: initial valid rail rise not observed")
        rises = [moment for moment, rising in _crossings(run.time, rail, minimum) if rising]
        if not rises and _expects_power(settings):
            failures.append(f"{run.corner}: 3V3 never reaches {mcu['supply_voltage'].min} V")
        for moment in rises:
            start, end = moment - before, moment + hold
            if start < run.time[0] or end > run.time[-1]:
                failures.append(f"{run.corner}: reset window not observed for rise at {moment * 1e3:.1f} ms")
                continue
            first = bisect.bisect_right(run.time, start) - 1
            last = bisect.bisect_left(run.time, end)
            highest = max(enable[first:last + 1])
            margin = min(margin, limit - highest)
            if highest > limit:
                failures.append(f"{run.corner}: EN reaches {highest:.2f} V in reset window around 3V3 becoming valid"
                                f" at {moment * 1e3:.1f} ms")
            rail_start = bisect.bisect_left(run.time, moment)
            if min(rail[rail_start:last + 1]) < minimum:
                failures.append(f"{run.corner}: 3V3 falls below its minimum during the reset hold")
    passed = "No supply event" if margin == math.inf else (
        f"EN stays {margin:.2f} V below its {limit} V reset level for {hold * 1e6:.0f} us after every rail rise")
    return _result("Reset sequencing", failures, f"{passed} ({mcu['supply_stable_before_enable'].source}).")


def _fuse_energy(run: _Run) -> float:
    """Integrate i2t over the portions of the run above the fuse's rated current."""
    rated = _limit(PARTS["0466.750NR"]["rated_current"].max)
    current, time = run.data["i(Vacc)"], run.time
    return sum((current[i] ** 2 + current[i - 1] ** 2) / 2 * (time[i] - time[i - 1])
               for i in range(1, len(time)) if max(abs(current[i]), abs(current[i - 1])) > rated)


def _check_stress(runs: list[_Run]) -> dict:
    relay, buck, fuse = PARTS["AQY212S"], PARTS["LMR36510A"], PARTS["0466.750NR"]
    limits = (
        ("LED current", lambda run: max(run.peak(f"i(Vled_{name})") for name in _CHANNELS),
         min(_limit(relay["led_recommended_current"].max), _limit(PARTS["ESP32-MINI-1"]["source_current"].typ)), "A"),
        ("buck input", lambda run: run.peak("v(ACC_PROTECTED)"), _limit(buck["input_voltage"].max), "V"),
        ("inductor current", lambda run: run.peak("i(Vl1)"),
         min(_limit(buck["current_limit"].max), _limit(PARTS["SRP7028A-220M"]["saturation_current"].typ)), "A"),
        ("buck output current", lambda run: run.data["i(Vl1)"][-1], _limit(buck["output_current"].max), "A"),
        # The deck clamps this current at the same value, so solver error alone can lift a sample above it.
        ("LDO current", lambda run: run.peak("i(Vldo)"),
         _limit(PARTS["AP2112K-3.3"]["output_current"].min) * (1 + _CLAMP_ERROR), "A"),
        ("fuse I2t", _fuse_energy, _limit(fuse["melting_i2t"].typ), "A2s"),
        ("fuse steady current", lambda run: -run.data["i(Vacc)"][-1], _limit(fuse["rated_current"].max), "A"),
    )
    failures, summary = [], []
    for label, measure, limit, unit in limits:
        corner, value = max(((run.corner, measure(run)) for run in runs), key=lambda item: item[1])
        summary.append(f"{label} {value:.3g} of {limit:.3g} {unit}")
        if value > limit:
            failures.append(f"{corner}: {label} {value:.3g} {unit} exceeds {limit:.3g} {unit}")
    return _result("Component stress", failures, "; ".join(summary) + ".")


def _check_drive(runs: list[_Run], channel: str) -> dict:
    relay = PARTS["AQY212S"]
    recommended, operate = _limit(relay["led_recommended_current"].min), _limit(relay["led_operate_current"].max)
    failures, weakest = [], math.inf
    for run in runs:
        spans = run.driven(channel)
        if not spans:
            failures.append(f"{run.corner}: GPIO never drives the LED")
            continue
        start, end = spans[0]
        weakest = min(weakest, _at(run.time, run.data[f"i(Vled_{channel})"], (start + end) / 2))
    if weakest < recommended:
        failures.append(f"LED current {weakest * 1e3:.2f} mA is below the recommended {recommended * 1e3:.0f} mA")
    return _result("LED drive margin", failures,
                   f"Weakest corner drives {weakest * 1e3:.2f} mA: {weakest / recommended:.2f} x the recommended minimum"
                   f" and {weakest / operate:.2f} x the guaranteed operate current ({relay['led_operate_current'].source}).")


def _check_pulse(runs: list[_Run], channel: str, supplied_ms: float) -> dict:
    relay = PARTS["AQY212S"]
    spec, allowance = _PULSE_SPEC_S[channel], _limit(relay["turn_on_time"].max) + _limit(relay["turn_off_time"].max) + 5e-4
    failures, widths = [], []
    for run in runs:
        driven, closed = run.driven(channel), run.contact(channel)
        if len(driven) != 1 or len(closed) != 1:
            failures.append(f"{run.corner}: {len(driven)} GPIO pulses and {len(closed)} contact closures, expected one each")
            continue
        gpio, width = driven[0][1] - driven[0][0], closed[0][1] - closed[0][0]
        widths.append(width)
        if abs(gpio - supplied_ms / 1000) > 1e-4:
            failures.append(f"{run.corner}: GPIO pulse {gpio * 1e3:.2f} ms differs from the captured {supplied_ms:g} ms")
        if abs(width - spec) > allowance:
            failures.append(f"{run.corner}: contact closed {width * 1e3:.2f} ms, specification {spec * 1e3:g} ms")
    observed = f"{min(widths) * 1e3:.2f} to {max(widths) * 1e3:.2f} ms" if widths else "none"
    return _result("Command pulse width", failures,
                   f"Contact closed {observed}; supplied {supplied_ms:g} ms; independent specification {spec * 1e3:g} ms"
                   f" within {allowance * 1e3:.1f} ms of relay switching time.")



def _check_interrupted(runs: list[_Run], channel: str) -> dict:
    relay = PARTS["AQY212S"]
    closing, release = _limit(relay["turn_on_time"].max) + 5e-4, _limit(relay["turn_off_time"].max) + 5e-4
    failures, latest = [], 0.0
    for run in runs:
        closed, running = run.contact(channel), run.running()
        if len(closed) != 1 or len(running) != 2:
            failures.append(f"{run.corner}: {len(closed)} contact closures and {len(running)} run periods, expected 1 and 2")
            continue
        (began, opened), halted = closed[0], running[0][1]
        latest = max(latest, opened - halted)
        if began > _COMMAND_S + closing or opened < _DISTURBANCE_S[0]:
            failures.append(f"{run.corner}: contact was closed from {began * 1e3:.2f} to {opened * 1e3:.2f} ms, not up to"
                            f" the disturbance at {_DISTURBANCE_S[0] * 1e3:g} ms")
        if not _DISTURBANCE_S[0] <= halted <= _DISTURBANCE_S[1] or opened > halted + release:
            failures.append(f"{run.corner}: MCU stopped at {halted * 1e3:.2f} ms and contact opened at {opened * 1e3:.2f} ms")
        if run.data["v(run)"][-1] < 0.5:
            failures.append(f"{run.corner}: MCU did not restart")
    return _result("Interrupted command", failures,
                   f"Contact is closed when the disturbance starts, opens within {latest * 1e3:.2f} ms of the MCU stopping"
                   " and stays open after restart.")


def _check_fault(runs: list[_Run], settings: dict, channel: str | None) -> dict:
    failures = []
    for run in runs:
        if any(run.contact(name) for name in _CHANNELS):
            failures.append(f"{run.corner}: a contact closed")
        if settings["fault"] == "open_led" and not (channel and run.driven(channel)):
            failures.append(f"{run.corner}: GPIO never drove the open LED, so the fault was not exercised")
        if settings["fault"] == "open_fuse" and not _expects_power(settings) and run.peak("v(3V3)") > 0.1:
            failures.append(f"{run.corner}: 3V3 reached {run.peak('v(3V3)'):.2f} V through an open fuse")
    passed = "GPIO drives but no contact closes" if settings["fault"] == "open_led" else "No rail and no contact closes"
    return _result("Fault response", failures, f"{passed} in every corner.")


def _check_startup(runs: list[_Run]) -> dict:
    failures, latest = [], 0.0
    for run in runs:
        running = run.running()
        changes = len(_crossings(run.time, run.data["v(sel)"], 0.5))
        if len(running) != 1 or running[0][1] < run.time[-1]:
            failures.append(f"{run.corner}: MCU run periods {[(round(a * 1e3, 1), round(b * 1e3, 1)) for a, b in running]}")
        else:
            latest = max(latest, running[0][0])
        if changes > 1:
            failures.append(f"{run.corner}: power mux changed source {changes} times")
    return _result("Startup", failures, f"MCU runs within {latest * 1e3:.1f} ms in every corner and the mux selects once at most.")



def _check_priority(runs: list[_Run], settings: dict) -> dict:
    usb_only = settings["scenario"] == "usb"
    failures, worst = [], 0.0
    for run in runs:
        blocked = run.data["i(Vmux1)" if usb_only else "i(Vmux2)"]
        settled = [abs(value) for moment, value in zip(run.time, blocked, strict=True) if moment > run.time[-1] - 0.05]
        worst = max(worst, *settled)
        if (run.data["v(sel)"][-1] > 0.5) == usb_only:
            failures.append(f"{run.corner}: mux selects {'buck' if usb_only else 'USB'} at the end")
    if worst > _MUX_LEAK_A:
        failures.append(f"{worst * 1e3:.3f} mA flows through the path that must be blocked")
    return _result("Source priority", failures,
                   f"Expected source selected; the blocked path carries at most {worst * 1e6:.1f} uA"
                   f" (limit {_MUX_LEAK_A * 1e3:g} mA).")


def _longest_low_exposure(run: _Run) -> float:
    minimum = _limit(PARTS["ESP32-MINI-1"]["supply_voltage"].min)
    low = _intervals(run.time, [-value for value in run.data["v(3V3)"]], math.nextafter(-minimum, math.inf))
    running = _intervals(run.time, run.data["v(run)"], math.nextafter(0.5, math.inf))
    return max((max(0.0, min(b, d) - max(a, c)) for a, b in low for c, d in running), default=0.0)


def _check_power_down(runs: list[_Run], settings: dict) -> dict:
    failures, voltages, exposure = [], [], 0.0
    start, fall = _DISTURBANCE_S[0], ASSUMPTIONS["accessory_decay_time"].nominal
    for run in runs:
        periods = run.running()
        exposure = max(exposure, _longest_low_exposure(run))
        if not (run.time[0] <= start <= run.time[-1] and periods and periods[0][0] < start
                and _at(run.time, run.data["v(run)"], start) > 0.5):
            failures.append(f"{run.corner}: MCU was not running before the supply fell")
        if len(periods) != 1 or not start < periods[0][1] < run.time[-1] or run.data["v(run)"][-1] > 0.5:
            failures.append(f"{run.corner}: MCU run periods {periods}; expected one ending after {start:g} s")
            continue
        voltages.append(settings["voltage"] * max(0.0, 1 - (periods[0][1] - start) / fall))
    observed = f"{min(voltages):.3f} to {max(voltages):.3f} V" if voltages else "not observed"
    return _result("Power-down", failures,
                   f"MCU stops at accessory source {observed}; longest below-minimum exposure {exposure * 1e3:.2f} ms.")


def _handover_load_issues(run: _Run, vector: str, start: float, end: float) -> list[str]:
    path, load = run.data[vector], run.data["i(Vload)"]
    samples = [(_at(run.time, path, start), _at(run.time, load, start)),
               (_at(run.time, path, end), _at(run.time, load, end))]
    samples += [(current, measured) for moment, current, measured in zip(run.time, path, load, strict=True)
                if start <= moment <= end]
    if any(measured <= _MUX_LEAK_A for _, measured in samples):
        return [f"{run.corner}: load current too small to verify the supply path"]
    current, measured = max(samples, key=lambda item: abs(item[0] - item[1]) - (
        _MUX_LEAK_A + _HANDOVER_LOAD_RELATIVE_TOLERANCE * item[1]))
    tolerance = _MUX_LEAK_A + _HANDOVER_LOAD_RELATIVE_TOLERANCE * measured
    if abs(current - measured) > tolerance:
        return [(f"{run.corner}: {vector} {current * 1e3:.3f} mA differs from load {measured * 1e3:.3f} mA"
                 f" by more than {tolerance * 1e3:.3f} mA")]
    return []


def _check_handover(runs: list[_Run]) -> dict:
    failures, outage, lowest = [], 0.0, math.inf
    start = _DISTURBANCE_S[0]
    for run in runs:
        selector, rail = run.data["v(sel)"], run.data["v(3V3)"]
        periods = run.running()
        running_before = (run.time[0] <= start <= run.time[-1] and periods and periods[0][0] < start
                          and _at(run.time, run.data["v(run)"], start) > 0.5)
        if not running_before:
            failures.append(f"{run.corner}: MCU was not running before the supply fell")
        changes = [(moment, rising) for moment, rising in _crossings(run.time, selector, 0.5) if moment >= start]
        if _at(run.time, selector, start) <= 0.5 or selector[-1] > 0.5 or len(changes) != 1 or changes[0][1]:
            failures.append(f"{run.corner}: mux changes after disturbance {changes}, final selection {selector[-1]:.2f}")
        if run.data["v(run)"][-1] <= 0.5:
            failures.append(f"{run.corner}: MCU is not running at the end")
        buck, usb = run.data["i(Vmux1)"], run.data["i(Vmux2)"]
        before = start - 0.05
        if run.time[0] > before or run.time[-1] < start:
            failures.append(f"{run.corner}: pre-handover current window not observed")
        else:
            buck_before = [_at(run.time, buck, before), _at(run.time, buck, start),
                           *(value for moment, value in zip(run.time, buck, strict=True) if before <= moment <= start)]
            usb_before = [_at(run.time, usb, before), _at(run.time, usb, start),
                          *(value for moment, value in zip(run.time, usb, strict=True) if before <= moment <= start)]
            if min(buck_before) <= _MUX_LEAK_A or max(map(abs, usb_before)) >= _MUX_LEAK_A:
                failures.append(f"{run.corner}: pre-handover buck minimum {min(buck_before) * 1e3:.3f} mA;"
                                f" USB leakage {max(map(abs, usb_before)) * 1e3:.3f} mA (limit {_MUX_LEAK_A * 1e3:g} mA)")
            failures.extend(_handover_load_issues(run, "i(Vmux1)", before, start))
        window_start = run.time[-1] - 0.05
        if run.time[0] > window_start:
            failures.append(f"{run.corner}: final 50 ms of buck current not observed")
            continue
        settled = [abs(value) for moment, value in zip(run.time, buck, strict=True) if moment >= window_start]
        worst = max(abs(_at(run.time, buck, window_start)), *settled)
        if worst >= _MUX_LEAK_A:
            failures.append(f"{run.corner}: buck path carries {worst * 1e3:.3f} mA, limit {_MUX_LEAK_A * 1e3:g} mA")
        usb_after = [_at(run.time, usb, window_start),
                     *(value for moment, value in zip(run.time, usb, strict=True) if moment >= window_start)]
        if min(usb_after) <= _MUX_LEAK_A:
            failures.append(f"{run.corner}: USB path minimum {min(usb_after) * 1e3:.3f} mA, limit {_MUX_LEAK_A * 1e3:g} mA")
        failures.extend(_handover_load_issues(run, "i(Vmux2)", window_start, run.time[-1]))
        if running_before:
            stopped = _intervals(run.time, [1 - value for value in run.data["v(run)"]], 0.5)
            outage = max([outage, *(max(0.0, end - max(begin, start)) for begin, end in stopped)])
        lowest = min(lowest, _at(run.time, rail, start),
                     *(value for moment, value in zip(run.time, rail, strict=True) if moment >= start))
    transition = f"reset with longest outage {outage * 1e3:.2f} ms" if outage else "rode through"
    return _result("Source handover", failures, f"MCU {transition}; lowest 3V3 during handover {lowest:.3f} V.")


def _check_handover_continuity(runs: list[_Run]) -> dict:
    failures = []
    worst = min(((value, run.corner) for run in runs
                 for moment, value in zip(run.time, run.data["v(3V3)"], strict=True)
                 if moment >= _DISTURBANCE_S[0]), default=(math.inf, "unobserved"))
    longest = 0.0
    for run in runs:
        start = _DISTURBANCE_S[0]
        if not run.time[0] <= start < run.time[-1]:
            failures.append(f"{run.corner}: transfer window not observed")
            continue
        rail = [_at(run.time, run.data["v(3V3)"], start),
                *(v for t, v in zip(run.time, run.data["v(3V3)"], strict=True) if t >= start)]
        if min(rail) < 3.0 or max(rail) > 3.6:
            failures.append(f"{run.corner}: rail {min(rail):.3f}–{max(rail):.3f} V")
        if (_at(run.time, run.data["v(EN)"], start) < run.p["enable_high"] * rail[0]
            or any(en < run.p["enable_high"] * voltage for t, en, voltage in
               zip(run.time, run.data["v(EN)"], run.data["v(3V3)"], strict=True) if t >= start)):
            failures.append(f"{run.corner}: EN invalid")
        stopped = _intervals(run.time, [1 - value for value in run.data["v(run)"]], 0.5)
        outage = max([0.0, *(max(0.0, end - max(begin, start)) for begin, end in stopped)])
        longest = max(longest, outage)
        if (_at(run.time, run.data["v(run)"], start) <= 0.5
            or any(value <= 0.5 for moment, value in zip(run.time, run.data["v(run)"], strict=True)
                   if moment >= start)):
            failures.append(f"{run.corner}: run interrupted {outage * 1e3:.2f} ms")
    detail = f"worst {worst[1]} {worst[0]:.3f} V; longest interruption {longest * 1e3:.2f} ms"
    return _result("Handover continuity", failures, detail) if not failures else {
        "name": "Handover continuity", "status": "fail", "detail": f"{detail}; {'; '.join(failures)}"[:900]}



def _check_sweep(runs: list[_Run], settings: dict) -> dict:
    buck, supply, diode_drop = PARTS["LMR36510A"], PARTS["ESP32-MINI-1"]["supply_voltage"], 0.8
    required = _limit(buck["uvlo_rising"].max) + diode_drop + 0.2
    minimum, maximum = _limit(supply.min), _limit(supply.max)
    failures, starts, lowest, highest = [], [], math.inf, -math.inf
    if settings["voltage"] < required + 1:
        failures.append(f"sweep must end at least 1 V above {required:.1f} V")
    for run in runs:
        running = run.running()
        if not running:
            failures.append(f"{run.corner}: MCU never runs up to {settings['voltage']:g} V")
            continue
        starts.append(running[0][0] / _SWEEP_S * settings["voltage"])
        samples = [(moment, value, state) for moment, value, state in zip(run.time, run.data["v(3V3)"], run.data["v(run)"], strict=True)
                   if moment / _SWEEP_S * settings["voltage"] >= required]
        start = required / settings["voltage"] * _SWEEP_S
        if (not samples or samples[0][0] > start + _SWEEP_STEP_S + 1e-12
                or not math.isclose(samples[-1][0], _SWEEP_S, abs_tol=1e-9)
                or not run.time[0] <= start <= run.time[-1]):
            failures.append(f"{run.corner}: regulation window not fully observed")
        else:
            samples.insert(0, (start, _at(run.time, run.data["v(3V3)"], start),
                               _at(run.time, run.data["v(run)"], start)))
        if any(state <= 0.5 for _, _, state in samples):
            failures.append(f"{run.corner}: MCU is not running over the whole range above {required:.1f} V")
        for _, value, _ in samples:
            lowest, highest = min(lowest, value), max(highest, value)
    if lowest < minimum or highest > maximum:
        failures.append(f"3V3 spans {lowest:.3f} to {highest:.3f} V above {required:.1f} V input, outside {supply.min} to"
                        f" {supply.max} V")
    observed = f"{min(starts):.2f} to {max(starts):.2f} V" if starts else "never"
    return _result("Regulation over input", failures,
                   f"MCU starts at {observed}; from {required:.1f} V (UVLO {buck['uvlo_rising'].max} V plus {diode_drop} V"
                   f" Schottky drop and margin) to {settings['voltage']:g} V the rail stays within {lowest:.3f} to"
                   f" {highest:.3f} V.")



def _evaluate(name: str, check, *arguments) -> dict:
    """Report unknown, never pass, when a datasheet limit the check needs is unavailable."""
    try:
        return check(*arguments)
    except MissingAcceptanceLimit:
        return {"name": name, "status": "unknown", "detail": "A datasheet limit this check needs is unavailable."}


def _checks(runs: list[_Run], settings: dict, pulses: dict[str, float]) -> list[dict]:
    scenario, fault, channel = settings["scenario"], settings["fault"], _channel(settings["scenario"])
    checks = [_evaluate("Supply rail", _check_rail, runs, settings),
              _evaluate("Inactive outputs", _check_inactive, runs, settings, pulses)]
    if scenario != "sweep":
        # The quasi-static sweep shortens the supervisor and boot delays, so its reset timing is not representative.
        checks.append(_evaluate("Reset sequencing", _check_sequencing, runs, settings))
    checks.append(_evaluate("Component stress", _check_stress, runs))
    if fault != "none":
        checks.append(_evaluate("Fault response", _check_fault, runs, settings, channel))
    elif channel:
        checks.append(_evaluate("LED drive margin", _check_drive, runs, channel))
        checks.append(_evaluate("Interrupted command", _check_interrupted, runs, channel) if scenario in _INTERRUPTED
                      else _evaluate("Command pulse width", _check_pulse, runs, channel, pulses.get(channel, 0.0)))
    if fault == "none" and scenario in ("startup", "usb", "both"):
        checks.append(_evaluate("Startup", _check_startup, runs))
    if fault == "none" and scenario in ("usb", "both", "brownout"):
        checks.append(_evaluate("Source priority", _check_priority, runs, settings))
    if scenario == "sweep":
        checks.append(_evaluate("Regulation over input", _check_sweep, runs, settings))
    if scenario == "decay":
        checks.append(_evaluate("Power-down", _check_power_down, runs, settings))
    if scenario in ("handover", "handover_command"):
        checks.append(_evaluate("Source handover", _check_handover, runs))
        checks.append(_evaluate("Handover continuity", _check_handover_continuity, runs))
    return checks



def _sample_indexes(run: _Run) -> list[int]:
    """Keep a uniform grid plus the samples around every state change, thinned evenly if there are too many."""
    count = len(run.time)
    keep = {round(index * (count - 1) / 600) for index in range(601)}
    states = ["v(run)", "v(sel)", *(f"{kind}_{name})" for name in _CHANNELS for kind in ("v(gpio", "i(Vloop"))]
    for vector in states:
        threshold = run.closed if vector.startswith("i(") else 1.0 if vector.startswith("v(gpio") else 0.5
        values = run.data[vector]
        for index in range(1, count):
            if (values[index - 1] < threshold) != (values[index] < threshold):
                keep.update((index - 1, index))
    ordered = sorted(keep)
    if len(ordered) <= _MAX_POINTS:
        return ordered
    return sorted({ordered[round(index * (len(ordered) - 1) / (_MAX_POINTS - 1))] for index in range(_MAX_POINTS)})


def _traces(run: _Run, indexes: list[int]) -> list[dict]:
    data = run.data

    def series(name: str, unit: str, values: list[float]) -> dict:
        return {"name": name, "unit": unit, "values": [values[index] for index in indexes]}

    def state(vector: str, threshold: float) -> list[float]:
        return [float(value >= threshold) for value in data[vector]]

    traces = [series(net, "V", data[f"v({net})"]) for net in
              ("ACC_IN", "ACC_FUSED", "ACC_PROTECTED", "BUCK_3V3", "MUX_PR1", "USB_5V", "USB_3V3", "3V3")]
    traces += [series("BUCK selected", "state", state("v(sel)", 0.5)),
               series("Load current demand", "mA", [value * 1e3 for value in data["i(Vload)"]]),
               series("MCU running", "state", state("v(run)", 0.5)),
               series("EN", "V", data["v(EN)"]), series("BOOT", "V", data["v(BOOT)"])]
    for name in _CHANNELS:
        label = name.upper()
        traces += [series(f"{label} GPIO", "V", data[f"v(gpio_{name})"]),
                   series(f"{label} LED current", "mA", [value * 1e3 for value in data[f"i(Vled_{name})"]]),
                   series(f"{label} contact", "state", state(f"i(Vloop_{name})", run.closed))]
    return traces


def _events(run: _Run) -> list[dict]:
    events = [{"time_ms": round(moment * 1e3, 3), "message": "MCU running" if rising else "MCU reset or unavailable"}
              for moment, rising in _crossings(run.time, run.data["v(run)"], 0.5)]
    for name in _CHANNELS:
        for kind, vector, threshold in (("GPIO", f"v(gpio_{name})", 1.0), ("contact", f"i(Vloop_{name})", run.closed)):
            events += [{"time_ms": round(moment * 1e3, 3), "message": f"{name.upper()} {kind} {'on' if rising else 'off'}"}
                       for moment, rising in _crossings(run.time, run.data[vector], threshold)]
    return sorted(events, key=lambda event: event["time_ms"])


def _limitations(settings: dict, parameters: dict) -> list[str]:
    assumptions = dict(ASSUMPTIONS)
    supervised = "sense_threshold" in parameters
    if supervised:
        assumptions["rail_trace_resistance"] = ROUTED_FEED
    assumed = "; ".join(f"{name.replace('_', ' ')} {entry.nominal:g} {entry.unit}" for name, entry in assumptions.items())
    limitations = [
        "Simulation is not physical validation. Thermal behaviour, distributed parasitics, RF, ESD, surge and the real wall panel are not modelled.",
        "The buck converter is an averaged current-mode model: no switching ripple, EMI or loop-stability result. TI's switching model does not run in ngspice (docs/buck-model.md).",
        "The power mux, LDO, ESP32 reset logic and PhotoMOS outputs are behavioural models built from datasheet limits, not vendor SPICE models.",
        f"Assumed values not given by any datasheet: {assumed}.",
        (f"Corners use {settings['tolerance_pct']:g} % base resistor tolerance. Temperature"
         f" ({settings['temperature_c']:g} C) widens resistor tolerances only; semiconductor limits are not temperature-fitted."),
        "Contacts drive an assumed test load. Contact voltage, current and transients at the real wall panel require measurement.",
    ]
    if supervised:
        limitations.extend([
            ("U7 monitors the protected accessory input. The model assumes 20 µs typical assertion, 12–28 ms release, "
             "a USB-controlled divider shunt and 6.2 µs typical mux dead time. Neither typical delay is a worst-case bound."),
            "R10/R11 use 0.1% at the 1% setting and 25 ppm/°C drift. Studies above 1% add the excess to both grades.",
            ("C16/C25/C28 and C17 use fixed Murata 3.3 V bias estimates (40% and 53% respectively, each varied ±20%). "
             "C27 uses ±10%. The 90.6 mΩ feed and 30 mΩ C28 branch model the example layout, not arbitrary reroutes."),
        ])
    else:
        limitations.append("Historical buck-divider priority circuit: C19 delays transfer. Source recovery can include a reset.")
    if settings["scenario"] == "crash":
        limitations.append("A crash is modelled as an MCU reset. A firmware hang that holds a GPIO high is not detected by this hardware.")
    if settings["scenario"] in ("brownout", "decay", "handover", "handover_command"):
        limitations.append("During a supply collapse the MCU keeps running between 3.0 V and the default 2.43 V brown-out level; firmware can select a higher level.")
    if settings["scenario"] == "sweep":
        limitations.append("The quasi-static sweep shortens supervisor and boot delays; reset timing is not representative.")
    if settings["scenario"] == "handover_command":
        limitations.append("The door command is the captured open-loop pulse started before handover, not live firmware.")
    return limitations


def _unavailable(settings: dict, reason: str) -> dict:
    return {"status": "unavailable", "engine": "none", "axis": "V" if settings["scenario"] == "sweep" else "ms",
            "x": [], "traces": [], "checks": [], "events": [], "limitations": [reason]}


def run_garage(design: dict, settings: dict, pulses: dict[str, float], *, drive: Drive | None = None) -> dict:
    """Solve a caller-validated garage design and settings at three corners."""
    try:
        _validate_drive(settings, drive)
    except ValueError as error:
        result = _unavailable(settings, str(error))
        if drive is not None:
            result["limitations"].extend(drive.limitations)
        return result
    if drive is not None:
        pulses = drive.pulse_ms
    sweep = settings["scenario"] == "sweep"
    if sweep and settings["voltage"] <= 0:
        return _unavailable(settings, "A sweep needs an accessory voltage above 0 V.")
    deadline = time.monotonic() + _BUDGET_S
    try:
        runs = []
        for corner in CORNERS:
            deck, stop = netlist(design, settings, pulses, corner, drive=drive)
            runs.append(_Run(corner, _solve_robustly(deck, stop, deadline), _parameters(design, settings, corner)))
    except (LabUnavailable, KeyError, TypeError) as error:
        result = _unavailable(settings, f"Simulation unavailable: {error}")
        if drive is not None:
            result["limitations"].extend(drive.limitations)
        return result
    nominal = runs[0]
    indexes = _sample_indexes(nominal)
    scale = settings["voltage"] / _SWEEP_S if sweep else 1e3
    return {
        "status": "simulated", "engine": "ngspice", "axis": "V" if sweep else "ms",
        "solver": {run.corner: {"version": getattr(run.data, "version", "unknown"),
                                "method": getattr(run.data, "method", "unknown")} for run in runs},
        "x": [nominal.time[index] * scale for index in indexes],
        "traces": _traces(nominal, indexes),
        "checks": _checks(runs, settings, pulses),
        "events": [] if sweep else _events(nominal),
        "limitations": _limitations(settings, nominal.p) + [
            "Solver by corner: " + "; ".join(
                f"{run.corner}: {getattr(run.data, 'version', 'unknown')}, "
                f"{getattr(run.data, 'method', 'unknown')}" for run in runs
            ) + "."
        ] + (drive.limitations if drive is not None else []),
    }


class GarageSettings(Record):
    scenario: Literal["startup", "door", "light", "lock", "brownout", "reset", "sweep", "usb", "both", "crash",
                      "decay", "handover", "handover_command"] = "startup"
    voltage: float = Field(default=20, ge=0, le=30)
    usb_voltage: float = Field(default=5, ge=0, le=5.25)
    load_ma: float = Field(default=100, ge=0, le=1000)
    tolerance_pct: float = Field(default=1, ge=0, le=20)
    temperature_c: float = Field(default=25, ge=-20, le=80)
    fault: Literal["none", "open_led", "open_fuse"] = "none"


CHANNEL_GPIO = MappingProxyType(dict(PINS))
TRACE_SCENARIOS = ("door", "light", "lock")
_REPLAY_LIMITATION = "GPIO timing replays a recorded pin trace; the emulator did not respond to this circuit."
_CAPTURE_LIMITATION = "GPIO timing replays the pinned host RMT capture, not live firmware."
_FEATURED_LIMIT = 8


def capture_identity(data: bytes | None = None) -> dict:
    if data is None:
        data = CAPTURE.read_bytes()
    return {"kind": "capture", "method": "calculation", "sha256": hashlib.sha256(data).hexdigest()}


def featured_traces(traces: list[dict], scenario: str) -> list[str]:
    names = [trace["name"] for trace in traces]
    if len(names) <= _FEATURED_LIMIT:
        return names
    channel = scenario.upper() if scenario in ("lock", "light") else "DOOR"
    wanted = ["3V3", "MCU running", f"{channel} GPIO", f"{channel} LED current", f"{channel} contact"]
    if scenario in ("startup", "usb", "both", "sweep"):
        wanted[2:5] = ["BUCK_3V3", "USB_3V3", "BUCK selected", "Load current demand"]
    return [name for name in wanted if name in names]


def _featured(result: dict, settings: dict) -> dict:
    result["featured"] = featured_traces(result.get("traces", []), settings["scenario"])
    return result


def run_model(design: dict, settings: dict) -> dict:
    capture_bytes = CAPTURE.read_bytes()
    capture = json.loads(capture_bytes)
    result = run_garage(design, settings, validate(capture))
    result["capture"] = capture
    result["stimulus"] = capture_identity(capture_bytes)
    result["limitations"].append(_CAPTURE_LIMITATION)
    return _featured(result, settings)


def replay_model(design: dict, settings: dict, trace: PinTrace, declared: StimulusInput) -> dict:
    identity = cosim.trace_identity(trace, declared)
    drive = cosim.drive_from_trace(trace, settings["scenario"], DRIVE_COMMAND_S, DRIVE_LEAD_OUT_S,
                                   channels=CHANNEL_GPIO, scenarios=TRACE_SCENARIOS)
    result = run_garage(design, settings, {}, drive=drive)
    if result["status"] != "unavailable":
        result["stimulus"] = identity
        result["limitations"].append(_REPLAY_LIMITATION)
    return _featured(result, settings)


def _capture_sha256() -> str:
    return capture_identity()["sha256"]


def _waveform_sha256(data: Mapping[str, list[float]]) -> str:
    waveform = hashlib.sha256()
    for name in sorted(data):
        waveform.update(name.encode() + b"\0" + array("d", data[name]).tobytes())
    return waveform.hexdigest()


GARAGE_FIELDS = (
    select("scenario", "Scenario", [
        ("startup", "Startup"), ("door", "Door pulse"), ("light", "Light pulse"), ("lock", "Lock pulse"),
        ("brownout", "Brownout"), ("decay", "Slow power-down"), ("reset", "Reset"), ("sweep", "Supply sweep"),
        ("usb", "USB only"), ("both", "USB + supply"), ("handover", "Accessory loss with USB"),
        ("handover_command", "Accessory loss during door pulse"), ("crash", "Crash/recovery"),
    ]),
    number("voltage", "Supply voltage", 0, 30, 0.1, "V", {"key": "scenario", "not_in": ["usb"]}),
    number("usb_voltage", "USB voltage", 0, 5.25, 0.05, "V", {"key": "scenario", "in": ["usb", "both", "handover", "handover_command"]}),
    number("load_ma", "Load", 0, 1000, 10, "mA"),
    number("tolerance_pct", "Tolerance", 0, 20, 0.5, "%"),
    number("temperature_c", "Temperature", -20, 80, 1, "°C"),
    select("fault", "Fault", [("none", "None"), ("open_led", "Open LED"), ("open_fuse", "Open fuse")]),
)
_SCENARIOS = get_args(GarageSettings.model_fields["scenario"].annotation)
# Garage qualification also covers the stated accessory input range and the ESP32's required supply current.
_INPUT_RANGE_V = (12, 30)
_PEAK_LOAD_MA = 500
GARAGE_QUALIFICATION = (
    *({"scenario": scenario} for scenario in _SCENARIOS),
    {"scenario": "door", "fault": "open_led"},
    {"scenario": "door", "fault": "open_fuse"},
    *({"scenario": "door", "voltage": voltage} for voltage in _INPUT_RANGE_V),
    *({"scenario": scenario, "load_ma": _PEAK_LOAD_MA}
      for scenario in ("lock", "usb", "brownout", "sweep", "handover", "handover_command")),
    *({"scenario": scenario, "load_ma": _PEAK_LOAD_MA, "voltage": voltage}
      for scenario in ("handover", "handover_command") for voltage in _INPUT_RANGE_V),
)

def _fault_settings(settings: dict) -> dict:
    if settings.get("scenario", "door") != "door" or settings.get("fault", "none") != "none":
        raise ValueError("Recorded fault replay requires scenario door and fault none.")
    return GarageSettings.model_validate({**settings, "scenario": "door", "fault": "none"}).model_dump()


def _fault_run(design, settings, trace, declared, scenario):
    profile = acceptance_profile()
    timeline = cosim.fault_timeline(
        trace, declared, scenario, command_s=DRIVE_COMMAND_S, channels=CHANNEL_GPIO,
        relay_pins=tuple(pulse.gpio for pulse in profile.pulses), trigger_pin=profile.trigger_gpio,
        schedules={case.id: f"{profile.trigger}:{case.action}" for case in profile.faults},
    )
    from .fault_replay import run_fault

    result = run_fault(design, settings, timeline)
    refused = {"kind": "pin-trace", "sha256": timeline.identity["sha256"]}
    result["stimulus"] = refused if result["status"] == "unavailable" else timeline.identity
    result["fault_case"] = timeline.scenario_id
    return result


GARAGE = CircuitModel(
    id="garage",
    label="Garage",
    example="garage-controller",
    settings=GarageSettings,
    fields=GARAGE_FIELDS,
    part=part_row,
    run=run_model,
    qualification=GARAGE_QUALIFICATION,
    replay=replay_model,
    capture_sha256=_capture_sha256,
    assemble=assemble,
    export=policy.EXPORT,
    fault_replay=FaultReplay(settings=_fault_settings, run=_fault_run),
    # Preserve the exact pre-supervisor circuit and its failing transfer evidence
    # for saved projects. A changed part, value, package or connection is a new circuit.
    earlier_circuits=frozenset({"ea815ff0847d72578fe7b1b827af24a98bf5d9cf5c34b694c6325d5956fc07a6"}),
)
