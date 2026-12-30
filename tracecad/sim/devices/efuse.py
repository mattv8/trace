"""Exploratory single-FET eFuse behavioral models and control-pin helpers."""

import math
from typing import ClassVar

from ..connectivity import Element
from .decisions import decision, doubt, doubt_guard, held, reference, state, yes
from .power_path import _validate

EFUSE_MODELS = frozenset({"efuse_qod", "efuse_flt"})
OMITTED_BEHAVIOR_NOTE = (
    "Single-FET eFuse model is exploratory: external dvdt/ilim transfer laws, "
    "overvoltage clamp, thermal shutdown, and active reverse blocking are not modeled."
)

_OPEN_CUT = 0.1
_FINISHED = 1.1
_DECISION_PART = 1 / 200
_LONGEST_DECISION_S = 50e-9
_SLEW_EPS_V = 0.02
_FLT_PULL_S = 0.1
_OVERDRIVE_RATIO = 4.0  # Brief forward-limit overshoot allowance while the RC limiter settles.
_BLEED_OHM = 1e12
_CTRL_BLEED_OHM = 1e9
_PIN_CAP_F = 1e-12
_BODY_KNEE_V = 0.04
_BODY_EXP_CAP = 20.0
_MIN_BODY_OHM = 0.05
_ABOUT_PINS = {"powered": "IN", "enabled": "EN"}

_EFUSE_STATES: dict[str, str] = {
    "state": "",
    "limiting": "",
    "fault_latched": "",
    "retry_wait": "",
}
_EFUSE_STATE_CODES: dict[int, str] = {
    0: "off",
    1: "slewing",
    2: "on",
    3: "limiting",
    5: "fault_latched",
    6: "retry_wait",
}
_BASE_DEFAULTS: dict[str, float] = {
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
    "off_leakage_ohm": 1e7,
    "recovery": 0.0,
    "retry_cool_s": 2e-3,
    "rearm_v": 0.8,
    "body_diode_v": 0.65,
}
_BASE_BOUNDS: dict[str, tuple[float, float]] = {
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
    "off_leakage_ohm": (1e4, 1e12),
    "recovery": (0.0, 1.0),
    "retry_cool_s": (1e-5, 10.0),
    "rearm_v": (0.01, 60.0),
    "body_diode_v": (0.2, 2.0),
}
_BASE_LIMITATIONS: tuple[str, ...] = (
    OMITTED_BEHAVIOR_NOTE,
    ("Exploratory single-FET behavioral eFuse approximation with generic parameters. "
     "These defaults represent no characterized manufacturer part."),
    ("When the switch is off and VOUT exceeds VIN, current conducts back to VIN "
     "through a smooth body diode with drop body_diode_v. Active reverse blocking is absent."),
    ("Timing delays (startup, current-limit response, fault blanking, retry cooldown) "
     "and slew limiting use first-order RC states and smoothed transitions."),
    ("Before limit_response_s clamps the current, transient forward current can reach five times "
     "forward_limit_a (one times the limit plus four times the overdrive allowance)."),
    ("dvdt and ilim carry 1 Gohm numerical bleeds only; external parts on those nets do not alter "
     "output_slew_v_per_s or forward_limit_a. recovery=0 latches faults off until EN falls below "
     "en_threshold - en_hysteresis or IN falls below uvlo - uvlo_hysteresis."),
)


def _softplus_and_slope(x: float) -> tuple[float, float]:
    return math.log1p(math.exp(x)), 1.0 / (1.0 + math.exp(-x))


def body_diode_current_a(rev_v: float, body_diode_v: float, on_resistance: float) -> float:
    """Reverse body-diode current; mirrors the ngspice expression emitted by ``_EfuseEmitter``."""
    if rev_v <= 0.0:
        return 0.0
    x0 = -body_diode_v / _BODY_KNEE_V
    s0, m0 = _softplus_and_slope(x0)
    sc, mc = _softplus_and_slope(_BODY_EXP_CAP)
    x = (rev_v - body_diode_v) / _BODY_KNEE_V
    soft_x = sc + mc * (x - _BODY_EXP_CAP) if x > _BODY_EXP_CAP else math.log1p(math.exp(x))
    onset_v = _BODY_KNEE_V * (soft_x - s0 - m0 * (x - x0))
    return onset_v / max(on_resistance, _MIN_BODY_OHM)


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


def _validate_base(parameters: dict, bounds: dict[str, tuple[float, float]]) -> None:
    _validate(parameters, bounds)
    if parameters["uvlo_hysteresis"] >= parameters["uvlo"]:
        raise ValueError("uvlo_hysteresis must be below uvlo")
    if parameters["en_hysteresis"] >= parameters["en_threshold"]:
        raise ValueError("en_hysteresis must be below en_threshold")
    if not 0.2 < parameters["body_diode_v"] < 2.0:
        raise ValueError("body_diode_v must be strictly between 0.2 and 2.0 V")
    if parameters["recovery"] not in (0.0, 1.0):
        raise ValueError("recovery must be 0 (latch) or 1 (auto-retry)")


def _output_held(part: Element, corner: dict) -> bool:
    outputs = {
        node
        for terminal, node in zip(part.manifest["terminals"], part.nodes, strict=True)
        if terminal == "out"
    }
    return not outputs.isdisjoint(corner.get("held_nodes", ()))


class _EfuseBase:
    """Shared manifest metadata and guard wiring for single-FET eFuse models."""

    CURRENTS = ("path",)
    FAULTS = ()
    STATES: ClassVar[dict[str, str]] = _EFUSE_STATES
    STATE_CODES: ClassVar[dict[int, str]] = _EFUSE_STATE_CODES
    VERSIONS: ClassVar[dict[str, dict]] = {
        "1": {
            "named_in_results": True,
            "states": _EFUSE_STATES,
            "state_codes": _EFUSE_STATE_CODES,
            "characterization": {"part": None, "facts": {}, "assumptions": {}},
        }
    }

    @staticmethod
    def context(part: Element, parts: list[Element], corner: dict) -> dict:
        return {"output_held": _output_held(part, corner)}

    @staticmethod
    def guards(part: Element, index: int) -> list[dict]:
        return [doubt_guard(part.ref, f"ef{role}z{index}", pin) for role, pin in _ABOUT_PINS.items()]


class EfuseQod(_EfuseBase):
    """Generic exploratory single-FET eFuse with quick-output-discharge pin (no active reverse block)."""

    TERMINALS = ("in", "out", "en", "dvdt", "ilim", "qod", "gnd")
    DEFAULTS: ClassVar[dict[str, float]] = {**_BASE_DEFAULTS, "qod_ohm": 250.0}
    LIMITATIONS: ClassVar[list[str]] = [
        *_BASE_LIMITATIONS,
        "Quick-output-discharge on qod is omitted when qod_ohm is 0.",
    ]
    _BOUNDS: ClassVar[dict[str, tuple[float, float]]] = {**_BASE_BOUNDS, "qod_ohm": (0.0, 1e6)}

    @staticmethod
    def validate(parameters: dict) -> None:
        _validate_base(parameters, EfuseQod._BOUNDS)
        discharge = parameters["qod_ohm"]
        if discharge != 0.0 and discharge < 1.0:
            raise ValueError("qod_ohm must be 0 or at least 1 ohm")

    @staticmethod
    def emit(part: Element, index: int, fault: str | None, *, output_held: bool = False) -> list[str]:
        if fault is not None:
            raise ValueError("unsupported eFuse fault")
        EfuseQod.validate(part.parameters)
        return _EfuseEmitter(index, part.nodes, part.parameters, variant="qod", output_held=output_held).emit()


class EfuseFlt(_EfuseBase):
    """Generic exploratory single-FET eFuse with open-drain fault pin (no active reverse block)."""

    TERMINALS = ("in", "out", "en", "dvdt", "ilim", "flt", "gnd")
    DEFAULTS: ClassVar[dict[str, float]] = dict(_BASE_DEFAULTS)
    LIMITATIONS: ClassVar[list[str]] = list(_BASE_LIMITATIONS)
    _BOUNDS: ClassVar[dict[str, tuple[float, float]]] = dict(_BASE_BOUNDS)

    @staticmethod
    def validate(parameters: dict) -> None:
        _validate_base(parameters, EfuseFlt._BOUNDS)

    @staticmethod
    def emit(part: Element, index: int, fault: str | None, *, output_held: bool = False) -> list[str]:
        if fault is not None:
            raise ValueError("unsupported eFuse fault")
        EfuseFlt.validate(part.parameters)
        return _EfuseEmitter(index, part.nodes, part.parameters, variant="flt", output_held=output_held).emit()


class _EfuseEmitter:
    """Emit smooth, derivative-bounded ngspice lines for one single-FET eFuse instance."""

    def __init__(
        self,
        index: int,
        nodes: tuple[str, ...],
        parameters: dict[str, float],
        *,
        variant: str,
        output_held: bool,
    ):
        self._index = index
        self._vin, self._out, self._en, self._dvdt, self._ilim, self._aux, self._gnd = nodes
        self._p = parameters
        self._variant = variant
        self._output_held = output_held
        shortest = min(
            parameters["startup_delay_s"],
            parameters["limit_response_s"],
            parameters["fault_blanking_s"],
            parameters["retry_cool_s"],
        )
        self._within_s = min(_DECISION_PART * shortest, _LONGEST_DECISION_S)
        self._shared = f"efrefz{index}"
        self._lines = reference(self._shared, self._within_s)

    def _node(self, role: str) -> str:
        return f"ef{role}z{self._index}"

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

    def _body_diode_current(self, rev_v: str, ron: float) -> str:
        vf = self._p["body_diode_v"]
        x0 = -vf / _BODY_KNEE_V
        s0, m0 = _softplus_and_slope(x0)
        sc, mc = _softplus_and_slope(_BODY_EXP_CAP)
        raw_x = f"(({rev_v}-{vf:.17g})/{_BODY_KNEE_V:.17g})"
        # Linear tail above the cap keeps the value and slope continuous; exp() stays bounded.
        soft_x = (f"({raw_x}>{_BODY_EXP_CAP:.17g} ? ({sc:.17g}+{mc:.17g}*({raw_x}-{_BODY_EXP_CAP:.17g})) "
                  f": log(1+exp(min({raw_x},{_BODY_EXP_CAP:.17g}))))")
        onset_v = (f"({rev_v}<=0 ? 0 : "
                   f"{_BODY_KNEE_V:.17g}*({soft_x}-{s0:.17g}-{m0:.17g}*({raw_x}-({x0:.17g}))))")
        r_diode = max(ron, _MIN_BODY_OHM)
        return f"({onset_v}/{r_diode:.17g})"

    def emit(self) -> list[str]:
        p = self._p
        vin_v = self._volts(self._vin)
        out_v = self._volts(self._out)
        en_v = self._volts(self._en)
        drop_v = f"v({self._vin},{self._out})"
        rev_v = f"v({self._out},{self._vin})"

        powered_start = f"({vin_v}>={p['uvlo']:.17g})"
        enabled_start = f"({en_v}>={p['en_threshold']:.17g})"
        active_start = "0" if self._output_held else _all(powered_start, enabled_start)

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

        warm_node = self._decide(
            "warm",
            _hysteresis(out_v, 0.98 * p["rearm_v"], p["rearm_v"], held(self._node("warm"))),
            f"({out_v}>={p['rearm_v']:.17g})",
        )

        unclamped_node = self._node("unclamped")
        over_i = f"(v({unclamped_node})>{p['forward_limit_a']:.17g})"
        gate_node_name = self._node("gateon")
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

        # Single-FET eFuse has no active reverse blocking.
        can_conduct = _all(ready_cmd, _not(fault_active), _not(retry_active))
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

        ron = p["on_resistance"]
        ilim_eff = f"({p['forward_limit_a']:.17g}*(1+{_OVERDRIVE_RATIO:g}*min(max(v({ilim_excess_node}),0),1)))"
        unclamped_expr = (f"v({smooth_gate_node})*max(0,({_yes(ramp_done_node)} ? {drop_v} : "
                          f"min({drop_v},v({slew_node})-{out_v})))/{ron:.17g}")
        self._lines.append(f"b{unclamped_node} {unclamped_node} 0 v={unclamped_expr}")
        fwd_i = f"min({ilim_eff},v({unclamped_node}))"
        rev_channel_i = f"v({smooth_gate_node})*min(0,{drop_v})/{ron:.17g}"
        body_mag_i = self._body_diode_current(rev_v, ron)
        body_i = f"-(1-v({smooth_gate_node}))*{body_mag_i}"
        leak_i = f"({drop_v}/{p['off_leakage_ohm']:.17g})"
        at_rest = (
            f"-{body_mag_i}"
            if self._output_held
            else (f"({_all(powered_start, enabled_start)} "
                  f"? (min({p['forward_limit_a']:.17g},max(0,{drop_v})/{ron:.17g})+min(0,{drop_v})/{ron:.17g}) "
                  f": -{body_mag_i})")
        )
        total_i = f"(time>0 ? ({fwd_i}+{rev_channel_i}+{body_i}+{leak_i}) : ({at_rest}+{leak_i}))"

        amp = self._node("amp")
        self._lines += [
            f"b{self._node('path')} {self._vin} {self._out} i={total_i}",
            f"b{amp} 0 {amp} i={total_i}",
            f"vpathz{self._index} {amp} 0 0",
        ]

        if self._variant == "qod":
            if p["qod_ohm"] > 0.0 and self._aux != self._gnd:
                qod_v = self._volts(self._aux)
                self._lines.append(
                    f"b{self._node('dis')} {self._aux} {self._gnd} "
                    f"i=({_not(ready_cmd)} ? max(0,{qod_v})/{p['qod_ohm']:.17g} : 0)"
                )
        else:
            flt_v = self._volts(self._aux)
            flt_asserted = _any(fault_active, retry_active, _yes(is_limiting_node))
            if self._aux != self._gnd:
                self._lines += [
                    f"rppfltbz{self._index} {self._aux} {self._gnd} {_CTRL_BLEED_OHM:.17g}",
                    (f"bppfltdz{self._index} {self._aux} {self._gnd} "
                     f"i={flt_v}*({flt_asserted} ? {_FLT_PULL_S:g} : 0)"),
                ]

        for label, pin in (("inb", self._vin), ("outb", self._out), ("enb", self._en)):
            if pin != self._gnd:
                self._lines.append(f"r{self._node(label)} {pin} {self._gnd} {_BLEED_OHM:.17g}")
        bleed_pins = (("dvdtb", self._dvdt), ("ilimb", self._ilim))
        if self._variant == "qod":
            bleed_pins = (*bleed_pins, ("qodb", self._aux))
        for label, pin in bleed_pins:
            if pin != self._gnd:
                self._lines.append(f"r{self._node(label)} {pin} {self._gnd} {_CTRL_BLEED_OHM:.17g}")
        if self._out != self._gnd:
            self._lines.append(f"c{self._node('outp')} {self._out} {self._gnd} {_PIN_CAP_F:.17g}")

        z = self._index
        codes = {name: code for code, name in _EFUSE_STATE_CODES.items()}
        state_expr = (
            f"({fault_active} ? {codes['fault_latched']} : "
            f"({retry_active} ? {codes['retry_wait']} : "
            f"({_yes(is_limiting_node)} ? {codes['limiting']} : "
            f"({_yes(slewing_node)} ? {codes['slewing']} : "
            f"({_yes(gate_node)} ? {codes['on']} : {codes['off']})))))"
        )
        self._lines += [
            f"bstatez{z} statez{z} 0 v={state_expr}",
            f"blimitingz{z} limitingz{z} 0 v=({_yes(is_limiting_node)} ? 1 : 0)",
            f"bfault_latchedz{z} fault_latchedz{z} 0 v={fault_out_expr}",
            f"bretry_waitz{z} retry_waitz{z} 0 v={retry_out_expr}",
        ]
        return self._lines


def inspect_efuse_controls(
    design: dict, ref: str, component: dict, binding: dict, model: dict,
) -> dict[str, dict]:
    """Describe external parts attached to unmodeled control inputs."""
    if model.get("kind") not in EFUSE_MODELS:
        return {}
    controls = {}
    for terminal, parameter in (("dvdt", "output_slew_v_per_s"), ("ilim", "forward_limit_a")):
        pad = binding["pin_map"].get(terminal)
        net = component["pins"].get(pad, "")
        others = sorted(
            part["ref"] for part in design.get("components", [])
            if part["ref"] != ref and net and net in part.get("pins", {}).values()
        )
        note = (
            f"External parts on {net}: {', '.join(others)}; transfer law not modeled, uses {parameter}."
            if others else f"No external part on {terminal} net; uses {parameter}."
        )
        controls[terminal] = {"pad": pad, "net": net, "external_parts": others, "note": note}
    return controls
