"""Exploratory behavioral protected power-path switch with slew, limit, reverse block, and fault recovery."""

from typing import ClassVar

from ..connectivity import Element
from .decisions import decision, doubt, doubt_guard, held, reference, state, yes
from .power_path import _validate

_OPEN_CUT = 0.1
_FINISHED = 1.1
_DECISION_PART = 1 / 200
_LONGEST_DECISION_S = 50e-9
_SLEW_EPS_V = 0.02
_FLT_PULL_S = 0.1
_OVERDRIVE_RATIO = 4.0  # Brief forward-limit overshoot allowance while the RC limiter settles.
_BLEED_OHM = 1e12
_PIN_CAP_F = 1e-12
_ABOUT_PINS = {"powered": "IN", "enabled": "EN", "revsense": "reverse voltage"}


def _not(condition: str) -> str:
    return f"!({condition})"


def _yes(node: str) -> str:
    return f"({yes(node)})"


def _all(*conditions: str) -> str:
    expression = conditions[-1]
    for condition in reversed(conditions[:-1]):
        expression = f"({condition} ? {expression} : 0)"
    return expression


def _any(*conditions: str) -> str:
    expression = conditions[-1]
    for condition in reversed(conditions[:-1]):
        expression = f"({condition} ? 1 : {expression})"
    return expression


def _hysteresis(signal: str, low: float, high: float, between: str) -> str:
    return f"({signal}>={high:.17g} ? 1 : ({signal}<={low:.17g} ? 0 : {between}))"


def _smooth_gate(done: str) -> str:
    offset = f"({done}-{_OPEN_CUT})"
    travel = f"({offset}/{1 - 2 * _OPEN_CUT:g})"
    return f"({offset}<=0 ? 0 : ({travel}>=1 ? 1 : {travel}^2*(3-2*{travel})))"


class ProtectedPowerPath:
    """Generic exploratory power-path protection switch; not a characterized part."""

    TERMINALS = ("in", "out", "en", "gnd", "flt")
    CURRENTS = ("path",)
    FAULTS = ()
    STATES: ClassVar[dict[str, str]] = {
        "state": "",
        "limiting": "",
        "reverse_blocked": "",
        "fault_latched": "",
        "retry_wait": "",
    }
    STATE_CODES: ClassVar[dict[int, str]] = {
        0: "off",
        1: "slewing",
        2: "on",
        3: "limiting",
        4: "reverse_blocked",
        5: "fault_latched",
        6: "retry_wait",
    }
    VERSIONS: ClassVar[dict[str, dict]] = {
        "1": {
            "named_in_results": True,
            "states": STATES,
            "state_codes": STATE_CODES,
            "characterization": {"part": None, "facts": {}, "assumptions": {}},
        }
    }
    DEFAULTS: ClassVar[dict[str, float]] = {
        "on_resistance": 0.05,
        "uvlo": 2.8,
        "uvlo_hysteresis": 0.15,
        "en_threshold": 1.2,
        "en_hysteresis": 0.1,
        "startup_delay_s": 1e-4,
        "output_slew_v_per_s": 5000.0,
        "forward_limit_a": 1.0,
        "limit_response_s": 1e-5,
        "fault_blanking_s": 5e-4,
        "reverse_trip_v": 0.04,
        "reverse_release_v": 0.015,
        "reverse_delay_s": 2e-6,
        "off_leakage_ohm": 1e7,
        "off_discharge_ohm": 0.0,
        "recovery": 0.0,
        "retry_cool_s": 2e-3,
        "rearm_v": 0.8,
    }
    LIMITATIONS: ClassVar[list[str]] = [
        ("Exploratory behavioral power-path approximation with generic parameters. "
         "These defaults represent no characterized manufacturer part."),
        ("Timing delays (startup, current-limit response, fault blanking, reverse response, retry cooldown) "
         "and slew limiting use first-order RC states and smoothed transitions."),
        ("Before limit_response_s clamps the current, transient forward current can reach five times "
         "forward_limit_a (one times the limit plus four times the overdrive allowance)."),
        ("Thermal shutdown, die SOA, junction heating, and supply quiescent current are not modeled. "
         "Output quick-discharge is omitted when off_discharge_ohm is 0."),
        ("Keep the external source contact separate in the bench stimulus. "
         "recovery=0 latches faults off until EN falls below en_threshold - en_hysteresis "
         "or IN falls below uvlo - uvlo_hysteresis; output undervoltage never clears a latched fault."),
    ]
    _BOUNDS: ClassVar[dict[str, tuple[float, float]]] = {
        "on_resistance": (1e-3, 10.0),
        "uvlo": (0.5, 60.0),
        "uvlo_hysteresis": (0.01, 5.0),
        "en_threshold": (0.2, 60.0),
        "en_hysteresis": (0.01, 5.0),
        "startup_delay_s": (1e-6, 1.0),
        "output_slew_v_per_s": (10.0, 1e8),
        "forward_limit_a": (1e-3, 50.0),
        "limit_response_s": (1e-7, 0.1),
        "fault_blanking_s": (1e-6, 1.0),
        "reverse_trip_v": (1e-3, 5.0),
        "reverse_release_v": (1e-4, 5.0),
        "reverse_delay_s": (1e-8, 0.05),
        "off_leakage_ohm": (1e4, 1e12),
        "off_discharge_ohm": (0.0, 1e6),
        "recovery": (0.0, 1.0),
        "retry_cool_s": (1e-5, 10.0),
        "rearm_v": (0.01, 60.0),
    }

    @staticmethod
    def validate(parameters: dict) -> None:
        _validate(parameters, ProtectedPowerPath._BOUNDS)
        if parameters["uvlo_hysteresis"] >= parameters["uvlo"]:
            raise ValueError("uvlo_hysteresis must be below uvlo")
        if parameters["en_hysteresis"] >= parameters["en_threshold"]:
            raise ValueError("en_hysteresis must be below en_threshold")
        if parameters["reverse_release_v"] >= parameters["reverse_trip_v"]:
            raise ValueError("reverse_release_v must be below reverse_trip_v")
        discharge = parameters["off_discharge_ohm"]
        if discharge != 0.0 and discharge < 1.0:
            raise ValueError("off_discharge_ohm must be 0 or at least 1 ohm")
        if parameters["recovery"] not in (0.0, 1.0):
            raise ValueError("recovery must be 0 (latch) or 1 (auto-retry)")

    @staticmethod
    def context(part: Element, parts: list[Element], corner: dict) -> dict:
        outputs = {
            node
            for terminal, node in zip(part.manifest["terminals"], part.nodes, strict=True)
            if terminal == "out"
        }
        return {"output_held": not outputs.isdisjoint(corner.get("held_nodes", ()))}

    @staticmethod
    def guards(part: Element, index: int) -> list[dict]:
        return [doubt_guard(part.ref, f"pp{role}z{index}", pin) for role, pin in _ABOUT_PINS.items()]

    @staticmethod
    def emit(part: Element, index: int, fault: str | None, *, output_held: bool = False) -> list[str]:
        if fault is not None:
            raise ValueError("unsupported protected power-path fault")
        ProtectedPowerPath.validate(part.parameters)
        return _Emitter(index, part.nodes, part.parameters, output_held=output_held).emit()


class _Emitter:
    """Emit smooth, derivative-bounded ngspice lines for one ProtectedPowerPath instance."""

    def __init__(self, index: int, nodes: tuple[str, ...], parameters: dict[str, float], *, output_held: bool):
        self._index = index
        self._vin, self._out, self._en, self._gnd, self._flt = nodes
        self._p = parameters
        self._output_held = output_held
        shortest = min(
            parameters["startup_delay_s"],
            parameters["limit_response_s"],
            parameters["fault_blanking_s"],
            parameters["reverse_delay_s"],
            parameters["retry_cool_s"],
        )
        self._within_s = min(_DECISION_PART * shortest, _LONGEST_DECISION_S)
        self._shared = f"pprefz{index}"
        self._lines = reference(self._shared, self._within_s)

    def _node(self, role: str) -> str:
        return f"pp{role}z{self._index}"

    def _volts(self, net: str) -> str:
        return f"v({net})" if self._gnd == "0" else f"v({net},{self._gnd})"

    def _at_once(self, node: str, target: str) -> str:
        return f"({target}-v({node}))/{self._within_s / 4:.17g}"

    def _decide(self, role: str, expression: str, at_start: str, within_s: float | None = None) -> str:
        node = self._node(role)
        self._lines += decision(node, self._shared, expression, within_s or self._within_s, at_start)
        if role in _ABOUT_PINS:
            self._lines += doubt(node, self._shared, within_s or self._within_s, expression)
        return node

    def _state(self, role: str, rate: str, at_start: str, *, local_ground: bool = False) -> str:
        node = self._node(role)
        ref = "0" if local_ground else self._shared
        self._lines += state(node, ref, rate, at_start)
        return node

    def emit(self) -> list[str]:
        p = self._p
        vin_v = self._volts(self._vin)
        out_v = self._volts(self._out)
        en_v = self._volts(self._en)
        drop_v = f"v({self._vin},{self._out})"
        rev_v = f"v({self._out},{self._vin})"

        powered_start = f"({vin_v}>={p['uvlo']:.17g})"
        enabled_start = f"({en_v}>={p['en_threshold']:.17g})"
        rev_start = f"({rev_v}>{p['reverse_trip_v']:.17g})"
        active_start = "0" if self._output_held else _all(powered_start, enabled_start, _not(rev_start))

        uvlo_deglitch = min(p["startup_delay_s"] / 10.0, 3e-6)
        uvlo_timer = self._state(
            "uvlotimer",
            (f"({vin_v}<{p['uvlo'] - p['uvlo_hysteresis']:.17g}) "
             f"? min(1/{uvlo_deglitch:.17g},{self._at_once(self._node('uvlotimer'), str(_FINISHED))}) "
             f": {self._at_once(self._node('uvlotimer'), '0')}"),
            "0",
        )
        powered_node = self._decide(
            "powered",
            (f"({vin_v}>={p['uvlo']:.17g}) ? 1 : "
             f"(v({uvlo_timer})>=1 ? 0 : {held(self._node('powered'))})"),
            powered_start,
        )
        enabled_node = self._decide(
            "enabled",
            _hysteresis(en_v, p["en_threshold"] - p["en_hysteresis"], p["en_threshold"], held(self._node("enabled"))),
            enabled_start,
        )
        ready_cmd = _all(_yes(powered_node), _yes(enabled_node))

        # Reverse voltage sensing and blocking.
        rev_sense_node = self._decide(
            "revsense",
            _hysteresis(rev_v, p["reverse_release_v"], p["reverse_trip_v"], held(self._node("revsense"))),
            rev_start,
        )
        gate_node_name = self._node("gateon")
        rev_timer_node = self._state(
            "revtimer",
            (f"{_all(_yes(rev_sense_node), _yes(gate_node_name))} "
             f"? min(1/{p['reverse_delay_s']:.17g},{self._at_once(self._node('revtimer'), str(_FINISHED))}) "
             f": {self._at_once(self._node('revtimer'), '0')}"),
            "0",
        )
        rev_blocked_node = self._decide(
            "revblk",
            (f"{_not(_yes(rev_sense_node))} ? 0 : "
             f"({_any(_not(_yes(gate_node_name)), f'(v({rev_timer_node})>=1)')} ? 1 : {held(self._node('revblk'))})"),
            rev_start,
        )

        # Warm-output detection governs soft-start delay only (never clears a latched fault).
        warm_node = self._decide(
            "warm",
            _hysteresis(out_v, 0.98 * p["rearm_v"], p["rearm_v"], held(self._node("warm"))),
            f"({out_v}>={p['rearm_v']:.17g})",
        )

        # Forward current limit & fault recovery state nodes (defined ahead of start/gate).
        unclamped_node = self._node("unclamped")
        over_i = f"(v({unclamped_node})>{p['forward_limit_a']:.17g})"
        limit_sense_node = self._decide("overi", _all(_yes(gate_node_name), over_i), "0")
        ilim_excess_node = self._state(
            "ilimex",
            (f"{_yes(limit_sense_node)} ? -max(0,v({self._node('ilimex')}))/{p['limit_response_s']:.17g} "
             f": (v({unclamped_node})<{0.9 * p['forward_limit_a']:.17g} "
             f"? (1-v({self._node('ilimex')}))/{2 * p['limit_response_s']:.17g} : 0)"),
            f"({active_start} ? 0 : 1)",
            local_ground=True,
        )
        is_limiting_node = self._decide(
            "limiting",
            (f"{_not(_yes(gate_node_name))} ? 0 : "
             + _hysteresis(
                 f"v({unclamped_node})",
                 0.99 * p["forward_limit_a"],
                 p["forward_limit_a"],
                 held(self._node("limiting")),
             )),
            "0",
        )
        blank_timer_node = self._state(
            "blank",
            (f"{_yes(limit_sense_node)} "
             f"? min(1/{p['fault_blanking_s']:.17g},{self._at_once(self._node('blank'), str(_FINISHED))}) "
             f": {self._at_once(self._node('blank'), '0')}"),
            "0",
        )

        if p["recovery"] == 0.0:
            fault_node = self._decide(
                "latch",
                (f"{_not(ready_cmd)} ? 0 : "
                 f"(v({blank_timer_node})>=1 ? 1 : {held(self._node('latch'))})"),
                "0",
            )
            fault_active = _yes(fault_node)
            retry_active = "0"
            fault_out_expr = f"({fault_active} ? 1 : 0)"
            retry_out_expr = "0"
        else:
            fault_active = "0"
            cool_node_name = self._node("cool")
            retry_node = self._decide(
                "retry",
                (f"{_not(ready_cmd)} ? 0 : "
                 f"(v({cool_node_name})>=1 ? 0 : "
                 f"(v({blank_timer_node})>=1 ? 1 : {held(self._node('retry'))}))"),
                "0",
            )
            self._state(
                "cool",
                (f"{_yes(retry_node)} "
                 f"? min(1/{p['retry_cool_s']:.17g},{self._at_once(cool_node_name, str(_FINISHED))}) "
                 f": {self._at_once(cool_node_name, '0')}"),
                "0",
            )
            retry_active = _yes(retry_node)
            fault_out_expr = "0"
            retry_out_expr = f"({retry_active} ? 1 : 0)"

        can_conduct = _all(ready_cmd, _not(fault_active), _not(retry_active), _not(_yes(rev_blocked_node)))
        start_timer_node = self._state(
            "startt",
            (f"{can_conduct} "
             f"? min(1/{p['startup_delay_s']:.17g},{self._at_once(self._node('startt'), str(_FINISHED))}) "
             f": ({_any(_not(_yes(warm_node)), fault_active, retry_active)} "
             f"? {self._at_once(self._node('startt'), '0')} "
             f": 0)"),
            f"{active_start} ? {_FINISHED} : 0",
        )
        gate_node = self._decide(
            "gateon",
            _all(can_conduct, f"(v({start_timer_node})>=1)"),
            active_start,
            within_s=4 * self._within_s,
        )
        smooth_gate_node = self._node("gate")
        self._lines.append(f"b{smooth_gate_node} {smooth_gate_node} 0 v={_smooth_gate(held(gate_node))}")

        # Output slew envelope: tracks VOUT while off, ramps toward VIN at output_slew_v_per_s once enabled.
        slew_start = (
            f"max(0,{out_v})"
            if self._output_held
            else f"({active_start} ? max(0,{vin_v}) : max(0,{out_v}))"
        )
        slew_node = self._state(
            "slew",
            (f"{_yes(gate_node)} "
             f"? (({vin_v}-v({self._node('slew')}))>=0 "
             f"? min({p['output_slew_v_per_s']:.17g},(max(0,{vin_v})-v({self._node('slew')}))/{2 * self._within_s:.17g}) "
             f": 0) "
             f": (max(0,{out_v})-v({self._node('slew')}))/{2 * self._within_s:.17g}"),
            slew_start,
            local_ground=True,
        )
        ramp_done_node = self._decide(
            "rampdone",
            (f"{_not(_yes(gate_node))} ? 0 : "
             f"(({vin_v}-v({slew_node})<={_SLEW_EPS_V:g}) ? 1 : {held(self._node('rampdone'))})"),
            active_start,
        )
        slewing_node = self._decide(
            "slewing",
            _all(_yes(gate_node), _not(_yes(ramp_done_node))),
            "0",
        )

        # Path current equations (smooth, bounded derivatives; leak included in measured current).
        ron = p["on_resistance"]
        ilim_eff = f"({p['forward_limit_a']:.17g}*(1+{_OVERDRIVE_RATIO:g}*min(max(v({ilim_excess_node}),0),1)))"
        unclamped_expr = (f"v({smooth_gate_node})*max(0,({_yes(ramp_done_node)} ? {drop_v} : "
                          f"min({drop_v},v({slew_node})-{out_v})))/{ron:.17g}")
        self._lines.append(f"b{unclamped_node} {unclamped_node} 0 v={unclamped_expr}")
        fwd_i = f"min({ilim_eff},v({unclamped_node}))"
        rev_i = f"v({smooth_gate_node})*min(0,{drop_v})/{ron:.17g}"
        leak_i = f"({drop_v}/{p['off_leakage_ohm']:.17g})"
        at_rest = (
            "0"
            if self._output_held
            else f"({_all(powered_start, enabled_start)} "
                 f"? min({p['forward_limit_a']:.17g},{drop_v}/{ron:.17g}) : 0)"
        )
        total_i = f"(time>0 ? ({fwd_i}+{rev_i}+{leak_i}) : ({at_rest}+{leak_i}))"

        amp = self._node("amp")
        self._lines += [
            f"b{self._node('path')} {self._vin} {self._out} i={total_i}",
            f"b{amp} 0 {amp} i={total_i}",
            f"vpathz{self._index} {amp} 0 0",
        ]

        # Optional quick-discharge resistor when switch is off.
        if p["off_discharge_ohm"] > 0.0:
            self._lines.append(
                f"b{self._node('dis')} {self._out} {self._gnd} "
                f"i=({_not(ready_cmd)} ? max(0,{out_v})/{p['off_discharge_ohm']:.17g} : 0)"
            )

        # Open-drain fault flag (pulled low during fault latch, retry wait, or active limiting).
        flt_v = self._volts(self._flt)
        flt_asserted = _any(fault_active, retry_active, _yes(is_limiting_node))
        self._lines += [
            f"r{self._node('fltb')} {self._flt} {self._gnd} 1g",
            f"b{self._node('fltd')} {self._flt} {self._gnd} i={flt_v}*({flt_asserted} ? {_FLT_PULL_S:g} : 0)",
        ]

        # Numerical ground bleeds on signal/power pins (avoid floating node errors).
        for label, pin in (("inb", self._vin), ("outb", self._out), ("enb", self._en)):
            if pin != self._gnd:
                self._lines.append(f"r{self._node(label)} {pin} {self._gnd} {_BLEED_OHM:.17g}")
        if self._out != self._gnd:
            self._lines.append(f"c{self._node('outp')} {self._out} {self._gnd} {_PIN_CAP_F:.17g}")

        # Exported observable state nodes (matching ngspice.py `v({observable}z{index})`).
        z = self._index
        codes = {name: code for code, name in ProtectedPowerPath.STATE_CODES.items()}
        state_expr = (
            f"({fault_active} ? {codes['fault_latched']} : "
            f"({retry_active} ? {codes['retry_wait']} : "
            f"({_yes(rev_blocked_node)} ? {codes['reverse_blocked']} : "
            f"({_yes(is_limiting_node)} ? {codes['limiting']} : "
            f"({_yes(slewing_node)} ? {codes['slewing']} : "
            f"({_yes(gate_node)} ? {codes['on']} : {codes['off']}))))))"
        )
        self._lines += [
            f"bstatez{z} statez{z} 0 v={state_expr}",
            f"blimitingz{z} limitingz{z} 0 v=({_yes(is_limiting_node)} ? 1 : 0)",
            f"breverse_blockedz{z} reverse_blockedz{z} 0 v=({_yes(rev_blocked_node)} ? 1 : 0)",
            f"bfault_latchedz{z} fault_latchedz{z} 0 v={fault_out_expr}",
            f"bretry_waitz{z} retry_waitz{z} 0 v={retry_out_expr}",
        ]
        return self._lines
