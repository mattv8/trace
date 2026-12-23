"""Exploratory, non-qualified behavioral power-path approximations."""

import math
from typing import ClassVar

from ..connectivity import Element

_SWITCH_WIDTH_V = 0.05  # Numerical interpolation, not device hysteresis.
_MODE_LOW_MAX_V = 0.35
_MODE_HIGH_MIN_V = 1.0
_AP2112_DISCHARGE_OHM = 60  # Diodes DS39724 Rev. 2-2, AP2112-3.3 electrical characteristics.


def _gate(voltage: str, threshold: float) -> str:
    return f"(0.5*(1+tanh(({voltage}-{threshold:.17g})/{_SWITCH_WIDTH_V})))"


def _validate(parameters: dict, bounds: dict[str, tuple[float, float]]) -> None:
    if set(parameters) != set(bounds):
        raise ValueError("invalid power-path parameters")
    for name, (lower, upper) in bounds.items():
        value = parameters[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"invalid {name}")  # noqa: TRY004 - validation contract
        if not math.isfinite(value) or not lower <= value <= upper:
            raise ValueError(f"invalid {name}")


def _startup_ramp(index: int, ground: str, output: str, selected: str, voltage: str) -> tuple[list[str], str]:
    """Return the v2 cold-start state and normalized voltage ceiling."""
    ramp, enabled, supply = (f"mux{name}z{index}" for name in ("ramp", "enabled", "supply"))
    state, on, vin = (f"v({node},{ground})" for node in (ramp, enabled, supply))
    # SLVSFG1A §§6.6–6.7: interpolate typical 10–90% times at 1.8 / 3.3 / 5.0 V.
    timing = (f"(0.9m+0.4m*min(max(({vin}-1.8)/1.5,0),1)"
              f"+0.4m*min(max(({vin}-3.3)/1.7,0),1))")
    warm = _gate(f"v({output},{ground})", 1.0)
    return [
        f"b{enabled} {enabled} {ground} v=min(max({selected},0),1)",
        f"b{supply} {supply} {ground} v={voltage}",
        f"c{ramp} {ramp} {ground} 1u",
        # With neither input selected, an energized output retains the bypass for a hot transfer.
        # Scale by 1 µF first: unscaled rates can overflow during DC Newton steps.
        # The 5 µs charge and 10 µs reset paths give 0.2 and 0.1 S respectively.
        (f"b{ramp} {ground} {ramp} i={on}*min((1-{state})*0.2,0.8u/{timing})"
         f"+(1-{on})*({warm}-{state})*0.1"),
        f"r{ramp} {ramp} {ground} 1g",
    ], f"min(max({state},0),1)"


class TPS2116:
    TERMINALS = ("gnd", "out1", "in1", "pr1", "mode", "in2", "out2")
    CURRENTS = ("primary", "secondary")
    FAULTS = ()
    DEFAULTS: ClassVar[dict[str, float]] = {"on_resistance": 0.04, "priority_reference": 1.0, "uvlo": 1.6}
    LIMITATIONS: ClassVar[list[str]] = [
        "Exploratory behavioral approximation, not a manufacturer model or measured validation.",
        "Cold-start slew uses typical datasheet 10–90% timings; propagation delay and startup current limiting are not modeled.",
        "No switchover delay, hysteresis, thermal behavior, or ST output.",
        "Reverse current is ideally blocked; operating outside rated limits is not modeled.",
        "Switch thresholds are numerically smoothed; brief overlap can occur near transitions.",
    ]
    # Manifest text participates in the pinned digests.
    VERSIONS: ClassVar[dict[str, dict]] = {
        "1": {
            "digest": "f7c056836bd87e356bbc113f0997320f8af99f5ac674e26b6de98dc90a03bb5e",
            "limitations": [
                "Exploratory steady-state approximation, not a manufacturer model or measured validation.",
                "No switchover delay, soft start, hysteresis, current limit, thermal behavior, or ST output.",
                "Reverse current is ideally blocked; operating outside rated limits is not modeled.",
                "Switch thresholds are numerically smoothed; brief overlap can occur near transitions.",
            ],
        },
        "2": {"digest": "6cce08bc9ca4fad9a754f6ac75f6fcaa29a6e27d610fdd9a96fdee29625799ec"},
    }
    _BOUNDS: ClassVar[dict[str, tuple[float, float]]] = {"on_resistance": (0.001, 10), "priority_reference": (0.1, 5.5),
               "uvlo": (0.1, 5.5)}

    @staticmethod
    def validate(parameters: dict) -> None:
        _validate(parameters, TPS2116._BOUNDS)

    @staticmethod
    def emit(part: Element, index: int, fault: str | None) -> list[str]:
        if fault is not None:
            raise ValueError("unsupported TPS2116 fault")
        TPS2116.validate(part.parameters)
        gnd, out1, in1, pr1, mode, in2, out2 = part.nodes
        p = part.parameters
        high = _gate(f"v({pr1},{gnd})", p["priority_reference"])
        valid1 = _gate(f"v({in1},{gnd})", p["uvlo"])
        valid2 = _gate(f"v({in2},{gnd})", p["uvlo"])
        # Interpolate only between the specified low and high MODE levels.
        mode_span = _MODE_HIGH_MIN_V - _MODE_LOW_MAX_V
        mode_ramp = f"min(max((v({mode},{gnd})-{_MODE_LOW_MAX_V})/{mode_span},0),1)"
        mode_high = f"({mode_ramp}^2*(3-2*{mode_ramp}))"
        first_higher = _gate(f"v({in1},{in2})", 0)
        select1 = f"{valid1}*({mode_high}*{high}+(1-{mode_high})*(1-{high})*{first_higher})"
        select2 = f"{valid2}*(1-{high})*({mode_high}+(1-{mode_high})*(1-{first_higher}))"
        if part.manifest.get("version") == "1" and mode == in1:
            select1 = f"{valid1}*(1-(1-{high})*{valid2})"
            select2 = f"{valid2}*(1-{high}*{valid1})"
        resistance = p["on_resistance"]
        startup = []
        headroom1, headroom2 = f"v(muxpz{index},{out1})", f"v(muxsz{index},{out1})"
        if part.manifest.get("version") == "2":
            # Evaluate each selector once for the ramp's enable and supply.
            # Keep the current paths direct for powered DC convergence.
            sel1_node, sel2_node = f"muxsel1z{index}", f"muxsel2z{index}"
            startup = [
                f"b{sel1_node} {sel1_node} {gnd} v={select1}",
                f"b{sel2_node} {sel2_node} {gnd} v={select2}",
            ]
            weight1, weight2 = f"v({sel1_node},{gnd})", f"v({sel2_node},{gnd})"
            selected = f"({weight1}+{weight2})"
            supply = f"({weight1}*v({in1},{gnd})+{weight2}*v({in2},{gnd}))/({selected}+1n)"
            ramp_lines, ramp = _startup_ramp(index, gnd, out1, selected, supply)
            startup.extend(ramp_lines)
            # The DC operating point describes settled supplies, not a startup event.
            ramp_drop = f"u(time-1p)*(1-{ramp})"
            headroom1 = f"({headroom1}-{ramp_drop}*v({in1},{gnd}))"
            headroom2 = f"({headroom2}-{ramp_drop}*v({in2},{gnd}))"
        return [
            *startup,
            f"vprimaryz{index} {in1} muxpz{index} 0",
            f"vsecondaryz{index} {in2} muxsz{index} 0",
            f"bmuxpz{index} muxpz{index} {out1} i={select1}*max(0,{headroom1}/{resistance:.17g})",
            f"bmuxsz{index} muxsz{index} {out1} i={select2}*max(0,{headroom2}/{resistance:.17g})",
            f"rmuxoutz{index} {out1} {out2} 1e-6" if out1 != out2 else f"rmuxleakz{index} {out1} {gnd} 1e12",
        ]


class AP2112:
    TERMINALS = ("vin", "gnd", "en", "out")
    CURRENTS = ("output",)
    FAULTS = ()
    DEFAULTS: ClassVar[dict[str, float]] = {"output_voltage": 3.3, "dropout_resistance": 0.25 / 0.6,
                "enable_threshold": 1.0}
    LIMITATIONS: ClassVar[list[str]] = [
        "Exploratory steady-state approximation, not a manufacturer model or measured validation.",
        "Dropout is modeled as a linear resistance; no startup, current limit, noise, or thermal behavior.",
        "Enable threshold is an assumption and reverse current is ideally blocked.",
        "Shutdown discharge uses the datasheet typical 60 Ω at low EN; the transition is smoothed.",
        "A parallel 1 MΩ numerical bleed keeps the output referenced even with no input headroom.",
    ]
    _BOUNDS: ClassVar[dict[str, tuple[float, float]]] = {"output_voltage": (0.1, 6), "dropout_resistance": (0.001, 10),
               "enable_threshold": (0.1, 6)}

    @staticmethod
    def validate(parameters: dict) -> None:
        _validate(parameters, AP2112._BOUNDS)

    @staticmethod
    def emit(part: Element, index: int, fault: str | None) -> list[str]:
        if fault is not None:
            raise ValueError("unsupported AP2112 fault")
        AP2112.validate(part.parameters)
        vin, gnd, en, out = part.nodes
        p = part.parameters
        regulated = f"({p['output_voltage']:.17g}-v({out},{gnd}))/0.001"
        dropout = f"v({vin},{out})/{p['dropout_resistance']:.17g}"
        enabled = _gate(f"v({en},{gnd})", p["enable_threshold"])
        return [
            f"voutputz{index} ldoinz{index} {out} 0",
            f"rldobleedz{index} {out} {gnd} 1meg",
            f"bldoz{index} {vin} ldoinz{index} i={enabled}*max(0,min({regulated},{dropout}))",
            f"bldodischargez{index} {out} {gnd} i=v({out},{gnd})*(1-{enabled})/{_AP2112_DISCHARGE_OHM}",
        ]
