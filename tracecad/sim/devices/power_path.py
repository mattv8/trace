"""Exploratory, non-qualified behavioral power-path approximations."""

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import ClassVar

from tracecad.lab_garage_parts import Assumption, Limit

from ..connectivity import Element

_SWITCH_WIDTH_V = 0.05  # Numerical interpolation, not device hysteresis.
_MODE_LOW_MAX_V = 0.35
_MODE_HIGH_MIN_V = 1.0
_AP2112_DISCHARGE_OHM = 60  # Diodes DS39724 Rev. 2-2, AP2112-3.3 electrical characteristics.

# Gates and timers of the break-before-make model run on a 100 V scale. A switch element tolerates a
# 50 mV change per solver step, so this scale resolves a transfer to 0.05 %.
_GATE_ON_V = 100
_GATE_OFF_V = 10  # A path does not conduct at or below this level.
_TIMER_DONE_V = 100  # The path turns on between this level and 1 V above it, never early.
_TIMER_REST_V = 120  # Reverse current has to drain a finished timer from here before the path opens.
_BEYOND_V = 13  # A step limit this far outside the 100 V range cuts a jump across the range to a tenth.
_SETTLED_BAND_V = 0.02  # Width of the PR1 decision in an operating point, just below its threshold.
_ORDERED = (("priority_hysteresis", "priority_reference"), ("uvlo_hysteresis", "uvlo"),
            ("reverse_release", "reverse_blocking"), ("mode_low", "mode_high"))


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
    for lower_name, upper_name in _ORDERED:
        if lower_name in parameters and upper_name in parameters and parameters[lower_name] >= parameters[upper_name]:
            raise ValueError(f"{lower_name} must be below {upper_name}")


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


def _emit_smoothed(part: Element, index: int, version: str) -> list[str]:
    """Versions 1 and 2: smoothed selectors without a gap between the sources."""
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
    if version == "1" and mode == in1:
        select1 = f"{valid1}*(1-(1-{high})*{valid2})"
        select2 = f"{valid2}*(1-{high}*{valid1})"
    resistance = p["on_resistance"]
    startup = []
    headroom1, headroom2 = f"v(muxpz{index},{out1})", f"v(muxsz{index},{out1})"
    if version == "2":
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


@dataclass(frozen=True)
class _Times:
    """Delays in seconds as functions of the input voltage expression they depend on."""

    switchover: Callable[[str], str]
    lead: Callable[[str], str]  # From turn-on to the start of the ramp.
    ramp: Callable[[str], str]  # From zero to full output.
    shortest_switchover: float


def _startup(delay: float, rise: float) -> tuple[float, float]:
    """Lead and ramp of a linear start whose delay is published to 10 % and whose rise from 10 to 90 %."""
    return delay - rise / 8, rise / 0.8


def _smoothstep(voltage: str, low: float, high: float) -> str:
    """0 up to low and 1 from high, with a slope that operating-point iterations can follow."""
    ramp = f"min(max(({voltage}-{low:.17g})/{high - low:.17g},0),1)"
    return f"({ramp}^2*(3-2*{ramp}))"


def _constant(seconds: float) -> Callable[[str], str]:
    return lambda _voltage: f"{seconds:.17g}"


def _published(at_1v8: float, at_3v3: float, at_5v: float) -> Callable[[str], str]:
    """Interpolate between typical values published for 1.8, 3.3 and 5 V inputs."""
    return lambda voltage: (
        f"({at_1v8:.17g}+{at_3v3 - at_1v8:.17g}*min(max(({voltage}-1.8)/1.5,0),1)"
        f"+{at_5v - at_3v3:.17g}*min(max(({voltage}-3.3)/1.7,0),1))")


class _BreakBeforeMake:
    """Two power paths, each with a gate and a turn-on timer.

    A path conducts once its timer has finished. The timer runs while the path is selected, the
    other one is open and the output is not above the input, so every turn-on takes the switchover
    delay. A transfer leaves both paths off for all of it, and one to a lower supply undershoots
    that supply, as in TI SLVSFG1A figures 6-1 and 7-1.

    Every state changes smoothly: a jump in a capacitor current stalls the solver at tight tolerances.
    """

    def __init__(self, index: int, nodes: tuple[str, ...], limits: dict[str, float], times: _Times):
        self._index, self._limits, self._times = index, limits, times
        self._ground, self._output, first, self._priority, self._mode, second = nodes
        self._inputs = {1: first, 2: second}
        self._settle = min(times.shortest_switchover / 200, 50e-9)
        self._lines: list[str] = []

    def emit(self) -> list[str]:
        self._ramp()
        self._select()
        for path in self._inputs:
            self._timer(path)
            self._gate(path)
        self._conduct(1, "primary")
        self._conduct(2, "secondary")
        return [*self._lines, f"r{self._node('leak')} {self._output} {self._ground} 1e12"]

    def _node(self, role: str) -> str:
        return f"mux{role}z{self._index}"

    def _level(self, role: str) -> str:
        return f"v({self._node(role)},{self._ground})"

    def _volts(self, net: str) -> str:
        return f"v({net},{self._ground})"

    def _state(self, role: str, rate: str) -> str:
        """An integrator driven by its rate of change per second."""
        node = self._node(role)
        self._lines += [
            f"c{node} {node} {self._ground} 1n",
            f"b{node} {self._ground} {node} i=1n*({rate})",
            f"r{node} {node} {self._ground} 1g",
        ]
        return self._level(role)

    def _function(self, role: str, expression: str) -> str:
        node = self._node(role)
        self._lines.append(f"b{node} {node} {self._ground} v={expression}")
        return self._level(role)

    def _comparator(self, role: str, signal: str, low: float, high: float) -> str:
        """A state that turns from 0 to 1 at high and back at low. At time zero the band reads as 0.

        Before it tips, the state creeps up to 3 % away from 0 or 1.
        """
        # -5 at low and 5 at high.
        position = self._function(
            f"{role}in", f"({signal}-{(low + high) / 2:.17g})/{(high - low) / 10:.17g}")
        state = self._level(role)
        # Positive feedback around tanh(8x) tips over at 0.7229 of the half band. Scaling by 0.73 puts
        # both thresholds 1 % inside the declared band, so a level at the published limit counts.
        # Inside the band both states satisfy the solver, and after a rejected step it keeps the wrong
        # one. With the limiter 2 % inside the band no step can pass a threshold, so the state tips
        # between the two.
        self._resolve_steps(f"{role}in", 0, 4.9)
        feedback = f"(time>0 ? 2*{state}-1 : -0.73)"
        return self._state(role, f"(0.5*(1+tanh(8*(0.146*{position}+{feedback})))-{state})/{self._settle:.17g}")

    def _decision(self, role: str, signal: str, low: float, high: float) -> str:
        """A comparator whose output stays at 0 or 1 until it tips."""
        return self._function(role, _smoothstep(self._comparator(f"{role}state", signal, low, high), 0.2, 0.8))

    def _resolve_steps(self, role: str, threshold: float, half_band: float = 0) -> None:
        """Make the solver take small steps while a signal approaches the threshold.

        ngspice has no internal events: with a coarse bench step its error control can jump over a
        whole transfer. The step limiter of a switch element prevents that. This one joins ground to
        ground, so it has no other effect. A threshold outside the signal's range makes the solver
        repeat any step in which the signal jumps towards it from the other end.
        """
        node = self._node(role)
        self._lines += [
            f".model {node}m sw(ron=1 roff=1e12 vt={threshold:.17g} vh={half_band:.17g})",
            f"s{node} {self._ground} {self._ground} {node} {self._ground} {node}m",
        ]

    def _select(self) -> None:
        """TI SLVSFG1A section 7.3.1, completed by the TPS2117 table in SLVSGZ5A section 7.4.1."""
        p = self._limits
        valid = {path: self._comparator(f"valid{path}", self._volts(net), p["uvlo"] - p["uvlo_hysteresis"], p["uvlo"])
                 for path, net in self._inputs.items()}
        reference = p["priority_reference"]
        high = self._comparator("high", self._volts(self._priority), reference - p["priority_hysteresis"], reference)
        manual = self._comparator("manual", self._volts(self._mode), p["mode_low"], p["mode_high"])
        # Between the margins the last choice holds, so start from the input that carries the settled load.
        lead = (f"(time>0 ? v({self._inputs[2]},{self._inputs[1]}) : "
                f"(i(vsecondaryz{self._index})>i(vprimaryz{self._index}) ? 100 : -100))")
        second = self._comparator("second", lead, -p["input1_margin"], p["input2_margin"])
        chosen = {1: f"{valid[1]}*({manual}*{high}+(1-{manual})*(1-{high})*(1-{second}))",
                  2: f"{valid[2]}*(1-{high})*({manual}+(1-{manual})*{second})"}
        for path, logic in chosen.items():
            # Opening a path moves the input that was compared. Deciding a second time, like a synchronizer,
            # makes every deselection last long enough to open the path and to empty its timer.
            self._decision(f"select{path}", logic, 0.2, 0.8)

    def _settled(self, path: int) -> str:
        """Share of a path for settled supplies. With MODE low, one-way paths let the higher input win."""
        p, supply = self._limits, self._inputs[path]
        valid = _smoothstep(self._volts(supply), p["uvlo"] - p["uvlo_hysteresis"], p["uvlo"])
        reference = p["priority_reference"]
        band = max(p["priority_hysteresis"], _SETTLED_BAND_V)
        high = _smoothstep(self._volts(self._priority), reference - band, reference)
        manual = _smoothstep(self._volts(self._mode), p["mode_low"], p["mode_high"])
        chosen = f"({manual}*{high}+(1-{manual})*(1-{high}))" if path == 1 else f"(1-{high})"
        return f"{valid}*{chosen}"

    def _timer(self, path: int) -> None:
        p, supply = self._limits, self._inputs[path]
        timer = self._level(f"timer{path}")
        reverse = self._decision(
            f"reverse{path}", f"v({self._output},{supply})", p["reverse_release"], p["reverse_blocking"])
        # A finished timer rides out reverse current for the response time before it restarts.
        done = self._function(f"done{path}", _smoothstep(timer, _TIMER_DONE_V, _TIMER_DONE_V + 1))
        free = self._function(f"free{path}", f"{self._level(f'select{path}')}*(1-{self._gate_on(3 - path)})")
        restart = f"-{timer}/{self._settle / 4:.17g}"
        run = (f"min(({_TIMER_REST_V}-{timer})/{self._settle:.17g},"
               f"{_TIMER_DONE_V}/{self._times.switchover(self._volts(supply))})")
        drain = f"({done}*-{(_TIMER_REST_V - _TIMER_DONE_V) / p['reverse_response']:.17g}+(1-{done})*{restart})"
        self._state(f"timer{path}", f"{free}*((1-{reverse})*{run}+{reverse}*{drain})+(1-{free})*{restart}")
        self._resolve_steps(f"timer{path}", _TIMER_DONE_V)
        # The first 0.2 % of the delay fills this window, which pins the start of the timer.
        self._function(f"start{path}", f"min(max(500*{timer},0),100)")
        self._resolve_steps(f"start{path}", 100 + _BEYOND_V)

    def _gate_on(self, path: int) -> str:
        return _smoothstep(self._level(f"gate{path}"), _GATE_OFF_V / 2, _GATE_OFF_V)

    def _gate(self, path: int) -> None:
        role = f"gate{path}"
        target = f"{_GATE_ON_V}*{self._level(f'select{path}')}*{self._level(f'done{path}')}"
        self._state(role, f"({target}-{self._level(role)})/{self._settle:.17g}")
        self._resolve_steps(role, -_BEYOND_V)

    def _ramp(self) -> None:
        """Cold start: from -1 to 0 the turn-on delay, from 0 to 1 the output ceiling as a share of the input."""
        gates = [self._level("gate1"), self._level("gate2")]
        # The input of the conducting path. Comparing two open gates would follow numerical noise.
        first, second = self._inputs.values()
        supply = self._function("supply", f"{self._volts(second)}+v({first},{second})*{gates[0]}/{_GATE_ON_V}")
        conducting = self._function("conducting", _smoothstep(f"({gates[0]}+{gates[1]})", _GATE_OFF_V / 2, _GATE_OFF_V))
        ramp, restart_voltage = self._level("ramp"), self._limits["restart_voltage"]
        rising = _smoothstep(ramp, -0.05, 0)
        climb = f"1/((1-{rising})*{self._times.lead(supply)}+{rising}*{self._times.ramp(supply)})"
        idle = f"(2*{_smoothstep(self._volts(self._output), 0.98 * restart_voltage, restart_voltage)}-1)"
        self._state("ramp", (f"{conducting}*min((1-{ramp})/5u,{climb})"
                             f"+(1-{conducting})*({idle}-{ramp})/{4 * self._settle:.17g}"))
        # A ramping gate cannot pull the output down; a settled one conducts both ways.
        self._function("twoway", _smoothstep(ramp, 0.99, 0.999))

    def _conduct(self, path: int, observable: str) -> None:
        sense, ramp = self._node(f"path{path}"), self._level("ramp")
        drop, resistance = f"v({sense},{self._output})", f"{self._limits['on_resistance']:.17g}"
        below_ceiling = self._function(
            f"head{path}", f"{drop}-(1-min(max({ramp},0),1))*{self._volts(sense)}")
        share = f"min(max(({self._level(f'gate{path}')}-{_GATE_OFF_V})/80,0),1)"
        self._lines += [
            f"v{observable}z{self._index} {self._inputs[path]} {sense} 0",
            (f"b{sense} {sense} {self._output} i=time>0 ? {share}*(max({below_ceiling},0)"
             f"+{self._level('twoway')}*min({below_ceiling},0))/{resistance} : 0"),
            # The operating point describes settled supplies. It needs smooth selectors, without the
            # gates in between, to converge inside a larger powered circuit.
            f"b{sense}s {sense} {self._output} i=time>0 ? 0 : {self._settled(path)}*max({drop},0)/{resistance}",
        ]


_TPS2116 = "TI TPS2116 datasheet SLVSFG1A, https://www.ti.com/lit/ds/symlink/tps2116.pdf"
_E2E = ("https://e2e.ti.com/support/power-management-group/power-management/f/power-management-forum/"
        "1158888/tps2116-hysteresis-of-the-vref-comparator")
_TPS2116_LIMITS = {
    "on_resistance": Limit(None, 0.040, 0.059, "ohm", f"{_TPS2116} section 6.5, 3.3 V input"),
    "priority_reference": Limit(0.92, 1.0, 1.08, "V", f"{_TPS2116} section 6.5"),
    "input1_margin": Limit(None, 0.1, None, "V", f"{_TPS2116} section 6.5 test conditions; {_E2E}"),
    "input2_margin": Limit(None, 0.2, None, "V", f"{_TPS2116} section 6.5 test conditions; {_E2E}"),
    "switchover_delay": Limit(None, 6.2e-6, None, "s", f"{_TPS2116} section 6.6, 3.3 V inputs"),
    "switchover_delay_1v8": Limit(None, 17.7e-6, None, "s", f"{_TPS2116} section 6.6, 1.8 V inputs"),
    "switchover_delay_5v": Limit(None, 8e-6, None, "s", f"{_TPS2116} section 6.6, 5 V inputs"),
    "reverse_blocking": Limit(None, 0.042, 0.070, "V", f"{_TPS2116} section 6.5, rising threshold"),
    "reverse_release": Limit(None, 0.017, 0.040, "V", f"{_TPS2116} section 6.5, falling threshold"),
    "reverse_response": Limit(None, 2e-6, None, "s", f"{_TPS2116} section 6.5, output 1 V above the input"),
}
_TPS2116_ASSUMPTIONS = {
    "priority_hysteresis": Assumption(1e-4, 0.004, 0.004, "V", (
        f"TI states that PR1 has no hysteresis ({_E2E}). 4 mV matches the garage Lab model.")),
    "uvlo": Assumption(1.6, 1.6, 1.6, "V", (
        "The minimum recommended input and the valid level of the truth table; TI publishes no threshold.")),
    "uvlo_hysteresis": Assumption(0.05, 0.05, 0.05, "V", "Not published."),
}
# Typical delay and 10-90 % rise of a cold start at 1.8, 3.3 and 5 V.
_TPS2116_STARTUP_S = ((1.4e-3, 0.9e-3), (1.2e-3, 1.3e-3), (1.0e-3, 1.7e-3))
_TPS2116_FIXED = {
    "startup_delay": Limit(None, 1.2e-3, None, "s", f"{_TPS2116} section 6.6: 1.4, 1.2 and 1.0 ms at 1.8, 3.3 and 5 V"),
    "startup_rise": Limit(None, 1.3e-3, None, "s", f"{_TPS2116} section 6.6: 0.9, 1.3 and 1.7 ms at 1.8, 3.3 and 5 V"),
    "restart_voltage": Limit(None, 1.0, None, "V", f"{_TPS2116} section 7.3.2"),
}
_TRANSFER_LIMITATIONS = [
    ("Every turn-on takes the whole switchover delay. A transfer to a lower input first waits until the output "
     "has fallen to reverse_release above it, so the output then drops below that input."),
    ("Between the MODE limits the last mode holds. With MODE high, a low PR1 selects IN2 even when it is absent, "
     "which turns both paths off."),
    ("A conducting path passes reverse current until the output has been reverse_blocking above the input for "
     "reverse_response. Resistance alone limits that current and the inrush after a transfer to a higher input."),
    ("A decision takes at most 0.25 µs, which is an assumption: no response time is published. An input that "
     "crosses its threshold repeatedly makes the load chatter, and the pace of that is indicative only."),
    "No current limit, thermal shutdown, ST output, supply current, or device reset after a fast input collapse.",
    "An operating point has no reverse current; between two close highest-input candidates both may share the load.",
]


class PowerMux:
    """Two-input break-before-make multiplexer for parts without a packaged model."""

    TERMINALS = ("gnd", "out", "in1", "pr1", "mode", "in2")
    CURRENTS = ("primary", "secondary")
    FAULTS = ()
    DEFAULTS: ClassVar[dict[str, float]] = {
        "on_resistance": 0.04, "priority_reference": 1.0, "priority_hysteresis": 0.004,
        "uvlo": 1.6, "uvlo_hysteresis": 0.05, "mode_low": 0.35, "mode_high": 1.0,
        "input1_margin": 0.1, "input2_margin": 0.2, "switchover_delay": 6.2e-6,
        "reverse_blocking": 0.042, "reverse_release": 0.017, "reverse_response": 2e-6,
        "startup_delay": 1.2e-3, "startup_rise": 1.3e-3, "restart_voltage": 1.0,
    }
    LIMITATIONS: ClassVar[list[str]] = [
        ("Exploratory behavioral approximation with declared parameters. The defaults describe no product; "
         "declare the values of the part under study."),
        *_TRANSFER_LIMITATIONS,
    ]
    VERSIONS: ClassVar[dict[str, dict]] = {"1": {
        "digest": "537210e697b6d0773f70c62b2a5a0f4e571ebcac8b59ff5f4d2a8fb8cc446d53",
        "characterization": {"part": None, "facts": {}, "assumptions": {}},
    }}
    _BOUNDS: ClassVar[dict[str, tuple[float, float]]] = {
        "on_resistance": (1e-4, 100), "priority_reference": (0.1, 60), "priority_hysteresis": (1e-4, 10),
        "uvlo": (0.1, 60), "uvlo_hysteresis": (1e-4, 10), "mode_low": (0.01, 60), "mode_high": (0.02, 60),
        "input1_margin": (1e-4, 10), "input2_margin": (1e-4, 10), "switchover_delay": (1e-7, 0.01),
        "reverse_blocking": (1e-3, 5), "reverse_release": (1e-4, 5), "reverse_response": (1e-8, 0.01),
        "startup_delay": (1e-6, 1), "startup_rise": (1e-6, 1), "restart_voltage": (0.01, 60),
    }

    @staticmethod
    def validate(parameters: dict) -> None:
        _validate(parameters, PowerMux._BOUNDS)
        if parameters["startup_delay"] <= parameters["startup_rise"] / 8:
            raise ValueError("startup_delay ends at 10 % of the ramp, so it must exceed startup_rise / 8")

    @staticmethod
    def emit(part: Element, index: int, fault: str | None) -> list[str]:
        if fault is not None:
            raise ValueError("unsupported power mux fault")
        PowerMux.validate(part.parameters)
        p = part.parameters
        lead, ramp = _startup(p["startup_delay"], p["startup_rise"])
        times = _Times(_constant(p["switchover_delay"]), _constant(lead), _constant(ramp), p["switchover_delay"])
        return _BreakBeforeMake(index, part.nodes, p, times).emit()


class TPS2116:
    TERMINALS = ("gnd", "out1", "in1", "pr1", "mode", "in2", "out2")
    CURRENTS = ("primary", "secondary")
    FAULTS = ()
    DEFAULTS: ClassVar[dict[str, float]] = (
        {name: limit.typ for name, limit in _TPS2116_LIMITS.items()}
        | {name: assumption.nominal for name, assumption in _TPS2116_ASSUMPTIONS.items()})
    LIMITATIONS: ClassVar[list[str]] = [
        "Exploratory behavioral approximation from typical datasheet values, not a manufacturer model or measured validation.",
        *_TRANSFER_LIMITATIONS,
        ("Switchover, start-up delay and slew interpolate the typical values for 1.8, 3.3 and 5 V inputs. "
         "TI publishes no maximum for them."),
    ]
    # Manifest text participates in the pinned digests.
    VERSIONS: ClassVar[dict[str, dict]] = {
        "1": {
            "digest": "f7c056836bd87e356bbc113f0997320f8af99f5ac674e26b6de98dc90a03bb5e",
            "parameters": {"on_resistance": 0.04, "priority_reference": 1.0, "uvlo": 1.6},
            "limitations": [
                "Exploratory steady-state approximation, not a manufacturer model or measured validation.",
                "No switchover delay, soft start, hysteresis, current limit, thermal behavior, or ST output.",
                "Reverse current is ideally blocked; operating outside rated limits is not modeled.",
                "Switch thresholds are numerically smoothed; brief overlap can occur near transitions.",
            ],
        },
        "2": {
            "digest": "6cce08bc9ca4fad9a754f6ac75f6fcaa29a6e27d610fdd9a96fdee29625799ec",
            "parameters": {"on_resistance": 0.04, "priority_reference": 1.0, "uvlo": 1.6},
            "limitations": [
                "Exploratory behavioral approximation, not a manufacturer model or measured validation.",
                "Cold-start slew uses typical datasheet 10–90% timings; propagation delay and startup current limiting are not modeled.",
                "No switchover delay, hysteresis, thermal behavior, or ST output.",
                "Reverse current is ideally blocked; operating outside rated limits is not modeled.",
                "Switch thresholds are numerically smoothed; brief overlap can occur near transitions.",
            ],
        },
        "3": {
            "digest": "05aa3af84df16135bd1f61346137197567c8731d1d1ae2d92c9c7ec999234d6c",
            "characterization": {
                "part": "TPS2116",
                "facts": {name: limit._asdict() for name, limit in (_TPS2116_LIMITS | _TPS2116_FIXED).items()},
                "assumptions": {name: assumption._asdict() for name, assumption in _TPS2116_ASSUMPTIONS.items()},
            },
        },
    }
    _SMOOTHED_BOUNDS: ClassVar[dict[str, tuple[float, float]]] = {
        "on_resistance": (0.001, 10), "priority_reference": (0.1, 5.5), "uvlo": (0.1, 5.5)}
    _BOUNDS: ClassVar[dict[str, tuple[float, float]]] = {
        **_SMOOTHED_BOUNDS, "priority_hysteresis": (1e-4, 1), "uvlo_hysteresis": (1e-4, 1),
        "input1_margin": (1e-3, 5.5), "input2_margin": (1e-3, 5.5), "switchover_delay": (1e-7, 1e-3),
        "switchover_delay_1v8": (1e-7, 1e-3), "switchover_delay_5v": (1e-7, 1e-3),
        "reverse_blocking": (1e-3, 1), "reverse_release": (1e-4, 1), "reverse_response": (1e-8, 1e-3)}

    @staticmethod
    def validate(parameters: dict) -> None:
        smoothed = set(parameters) == set(TPS2116._SMOOTHED_BOUNDS)
        _validate(parameters, TPS2116._SMOOTHED_BOUNDS if smoothed else TPS2116._BOUNDS)

    @staticmethod
    def emit(part: Element, index: int, fault: str | None) -> list[str]:
        if fault is not None:
            raise ValueError("unsupported TPS2116 fault")
        version = part.manifest.get("version", "3")
        if version != "3":
            _validate(part.parameters, TPS2116._SMOOTHED_BOUNDS)
            return _emit_smoothed(part, index, version)
        _validate(part.parameters, TPS2116._BOUNDS)
        p = part.parameters
        delays = [p[name] for name in ("switchover_delay_1v8", "switchover_delay", "switchover_delay_5v")]
        leads, ramps = zip(*(_startup(delay, rise) for delay, rise in _TPS2116_STARTUP_S), strict=True)
        times = _Times(_published(*delays), _published(*leads), _published(*ramps), min(delays))
        limits = {**p, "mode_low": _MODE_LOW_MAX_V, "mode_high": _MODE_HIGH_MIN_V,
                  "restart_voltage": _TPS2116_FIXED["restart_voltage"].typ}
        *nodes, second_output = part.nodes
        lines = _BreakBeforeMake(index, tuple(nodes), limits, times).emit()
        output = nodes[1]
        return lines if output == second_output else [*lines, f"rmuxoutz{index} {output} {second_output} 1e-6"]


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
