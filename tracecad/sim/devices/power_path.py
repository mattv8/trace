"""Exploratory, non-qualified behavioral power-path approximations."""

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import ClassVar

from ..characterization.records import Assumption, Limit
from ..connectivity import Element
from .decisions import decision, doubt, doubt_guard, held, reference, state, yes

_SWITCH_WIDTH_V = 0.05  # Numerical interpolation, not device hysteresis.
_MODE_LOW_MAX_V = 0.35
_MODE_HIGH_MIN_V = 1.0
_AP2112_DISCHARGE_OHM = 60  # Diodes DS39724 Rev. 2-2, AP2112-3.3 electrical characteristics.

# What the model adds to the declared values. docs/power-mux.md says what each of them can change.
_DECISION_PART = 1 / 200  # Time that a decision may take, as a part of the shortest declared time.
_LONGEST_DECISION_S = 50e-9
_GATE_FACTOR = 4  # A gate takes this much longer, or cutting its current would shake every lead of the circuit.
_EXACT = 1e-5  # A level this close to a threshold, as a share of it or of the band if that is narrower, has reached it.
_FINISHED = 1.1  # Where a finished timer or soft start rests, clear of its end at 1.
_EMPTY = 1e-6  # So low that the speed of emptying does not enter the next delay.
_AT_START = 2  # How many times further inside its band a level has to be at time zero, so that the run keeps the choice.
_REPETITIONS = 5  # In an operating point: so often in a row a decision has to be asked for before it changes.
_OPENING = 2  # From the decision to open until the current ends, in times of a decision. The response time contains it.
_BACKWARDS_V = 1e-4  # The solver repeats a step in which the output passes its input by more than this.
_OPEN = 0.1  # A path does not conduct before its gate has moved this far.
_DISCHARGED_V = 1e-3  # An output declared at no more than this starts with the turn-on delay.
_NARROWEST_BAND_V = 1e-4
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
        if {lower_name, upper_name} <= set(parameters):
            distance = parameters[upper_name] - parameters[lower_name]
            if distance < _NARROWEST_BAND_V * (1 - 1e-9):
                raise ValueError(f"{lower_name} must be at least {_NARROWEST_BAND_V * 1e3:g} mV below {upper_name}")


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
    shortest: float
    longest_switch: float
    ramp_start: float = -1.0  # Negative intercept for an empty output.


def _startup(delay: float, rise: float) -> tuple[float, float]:
    """Lead and ramp of a linear start whose delay is published to 10 % and whose rise from 10 to 90 %."""
    return delay - rise / 8, rise / 0.8


def _slack(threshold: float, other: float) -> float:
    """How close to a threshold a level has reached it. Far less than its accuracy, however far away the other one is."""
    return _EXACT * min(abs(threshold), abs(other - threshold))


def _constant(seconds: float) -> Callable[[str], str]:
    return lambda _voltage: f"{seconds:.17g}"


def _all(*conditions: str) -> str:
    """Short-circuit conjunction for 0/1 expressions, preserving left-to-right variable order."""
    expression = conditions[-1]
    for condition in reversed(conditions[:-1]):
        expression = f"({condition} ? {expression} : 0)"
    return expression



def _any(*conditions: str) -> str:
    """Short-circuit disjunction for 0/1 expressions, preserving left-to-right variable order."""
    expression = conditions[-1]
    for condition in reversed(conditions[:-1]):
        expression = f"({condition} ? 1 : {expression})"
    return expression



def _published(at_1v8: float, at_3v3: float, at_5v: float) -> Callable[[str], str]:
    """Interpolate between typical values published for 1.8, 3.3 and 5 V inputs."""
    def interpolate(voltage: str) -> str:
        first = f"({voltage}<=1.8 ? 0 : min(({voltage}-1.8)/1.5,1))"
        second = f"({voltage}<=3.3 ? 0 : min(({voltage}-3.3)/1.7,1))"
        return f"({at_1v8:.17g}+{at_3v3 - at_1v8:.17g}*{first}+{at_5v - at_3v3:.17g}*{second})"

    return interpolate

_UNSETTLED = ("there is no settled start. An input falls below its lockout when it carries the load, or the load pulls PR1 or MODE "
              "across a threshold. Declare the voltage of the output in initial_v, for example 0 V, to see how such a supply behaves")
# Decisions about voltages from outside, which may jump with every step of the solver.
_ABOUT_PINS = {"valid1": "IN1", "valid2": "IN2", "high": "PR1", "manual": "MODE", "second": "the voltage between IN1 and IN2",
               "blocked1": "the voltage between the output and IN1", "blocked2": "the voltage between the output and IN2",
               "charged": "the output"}


class _BreakBeforeMake:
    """Two power paths, each with a turn-on timer and a gate.

    A path is engaged once it is selected, the other one is open and the output is down to the release
    level. It conducts when its timer has then run for the switchover delay. A transfer therefore leaves
    both paths off for all of that delay, and one to a lower supply undershoots that supply, as in
    TI SLVSFG1A figures 6-1 and 7-1.

    At time zero the supplies have settled, and a level inside a band counts as above it. A supply that sags
    into its band under load therefore keeps its path, and an output above the release level keeps a path open.
    If the voltage of the output is declared instead (output_held), no path carries current at time zero and the
    soft start stands where the output stands.
    """

    def __init__(self, index: int, nodes: tuple[str, ...], limits: dict[str, float], times: _Times, *, output_held: bool):
        self._index, self._limits, self._times, self._output_held = index, limits, times, output_held
        self._ground, self._output, first, self._priority, self._mode, second = nodes
        self._inputs = {1: first, 2: second}
        self._within_s = min(_DECISION_PART * min(times.shortest, limits["reverse_response"]), _LONGEST_DECISION_S)
        self._settled: dict[str, str] = {}  # The decisions in an operating point, from 0 to 1.
        self._between: list[str] = []  # Whether one of them is neither.
        self._lines = reference(self._node("reference"), self._within_s)

    def emit(self) -> list[str]:
        for path, chosen in self._select().items():
            self._engage(path, chosen)
        self._soft_start()
        self._conduct(1)
        self._conduct(2)
        self._function("unsettled", f"time>0 ? 0 : {'+'.join(self._between) or 0}")
        return [*self._lines, f"r{self._node('leak')} {self._output} {self._ground} 1e12"]

    def _node(self, role: str) -> str:
        return f"mux{role}z{self._index}"

    def _volts(self, net: str) -> str:
        return f"v({net})" if self._ground == "0" else f"v({net},{self._ground})"

    def _is(self, role: str) -> str:
        return f"({yes(self._node(role))})"

    def _done(self, role: str) -> str:
        """How far a decision has moved its node from 0 to 1."""
        return held(self._node(role))

    def _moved(self, role: str) -> str:
        """The same with a rest at both ends, where it is exactly 0 or 1."""
        return f"min(max(({self._done(role)}-{_OPEN})/{1 - 2 * _OPEN:g},0),1)"

    def _decide(self, role: str, expression: str, at_start: str | None = None, within_s: float | None = None) -> str:
        node, shared = self._node(role), self._node("reference")
        self._lines += decision(node, shared, expression, within_s or self._within_s, at_start)
        if role in _ABOUT_PINS:
            self._lines += doubt(node, shared, within_s=self._within_s, expression=expression)
        return self._is(role)

    def _state(self, role: str, rate: str, at_start: str) -> str:
        """A quantity that changes by its rate per second."""
        self._lines += state(self._node(role), self._node("reference"), rate, at_start)
        return f"v({self._node(role)})"

    def _function(self, role: str, expression: str) -> str:
        node = self._node(role)
        self._lines.append(f"b{node} {node} 0 v={expression}")
        return f"v({node})"

    def _at_once(self, role: str, target: str) -> str:
        """The rate that takes a state to a target while the decision that caused it settles."""
        return f"({target}-v({self._node(role)}))/{self._within_s / 8:.17g}"

    def _hysteresis(self, signal: str, low: float, high: float, between: str, inside: int = 1) -> str:
        """1 from the upper threshold on, 0 from the lower one on, and in between what is given."""
        return (f"({signal}>={high - inside * _slack(high, low):.17g} ? 1"
                f" : ({signal}<={low + inside * _slack(low, high):.17g} ? 0 : {between}))")

    def _select(self) -> dict[int, str]:
        """TI SLVSFG1A section 7.3.1, completed by the TPS2117 table in SLVSGZ5A section 7.4.1."""
        p, (first, second) = self._limits, self._inputs.values()
        lockout = p["uvlo"] - p["uvlo_hysteresis"], p["uvlo"]
        trip = p["priority_reference"] - p["priority_hysteresis"], p["priority_reference"]
        levels = {"valid1": (first, *lockout), "valid2": (second, *lockout),
                  "high": (self._priority, *trip), "manual": (self._mode, p["mode_low"], p["mode_high"])}
        # At time zero a level inside its band counts as above it.
        starts = {role: f"({self._volts(net)}>{low + _AT_START * _slack(low, high):.17g})" for role, (net, low, high) in levels.items()}
        valid1, valid2, high, manual = (
            self._decide(role, self._hysteresis(self._volts(net), low, high, self._done(role)), starts[role])
            for role, (net, low, high) in levels.items())
        # The inputs are compared all the time, also while MODE or PR1 decide, and the last result counts once both are low.
        # That is an assumption, TI does not say it. The first result is IN1 for two valid inputs within the margins at time
        # zero. A run that starts with both low needs an input that keeps the load: IN1 if it can, otherwise IN2.
        at_start = self._leads(starts["valid1"], starts["valid2"], "0", _AT_START)
        if not self._output_held:
            for role in ("valid1", "valid2"):
                self._repeat(role, starts[role])
            for role in ("high", "manual"):
                self._follow(role, *levels[role])
            keeps = self._repeat("second", self._leads(starts["valid1"], starts["valid2"], self._answer("second"), _AT_START))
            at_start = f"({_any(starts['manual'], starts['high'])} ? {at_start} : {keeps})"
        higher = self._decide("second", self._leads(valid1, valid2, self._done("second")), at_start)
        return {1: _all(valid1, f"({manual} ? {high} : {_all(f'!{high}', f'!{higher}')})"),
                2: _all(valid2, f"!{high}", _any(manual, higher))}

    def _leads(self, valid1: str, valid2: str, last: str, inside: int = 1) -> str:
        """Whether IN2 is the higher input. One below its lockout does not take part in the comparison."""
        first, second = self._inputs.values()
        higher = self._hysteresis(f"v({second},{first})", -self._limits["input1_margin"], self._limits["input2_margin"], last, inside)
        return f"({valid1} ? ({valid2} ? {higher} : 0) : ({valid2} ? 1 : {last}))"

    def _repeat(self, role: str, question: str) -> str:
        """A yes or no in an operating point. The solver repeats the question with the voltages that follow from the answer.

        Those of one repetition can be far off, so the answer changes only after several in a row ask for it. The node
        counts them: from 0 up while the answer is no, from the top down while it is yes. If no answer lasts, the solver
        finds no operating point, and the run is refused by name.
        """
        node, top = self._node(f"{role}start"), 2 * _REPETITIONS - 1
        count = f"nint(v({node}))"
        self._lines.append(f"b{node} 0 {node} i=(time>0 ? 0 : ({question} ? ({count}>={_REPETITIONS - 1} ? {top} : {count}+1)"
                           f" : ({count}<={_REPETITIONS} ? 0 : {count}-1)))-v({node})")
        self._settled[role] = self._answer(role)
        return self._settled[role]

    def _answer(self, role: str) -> str:
        return f"(v({self._node(f'{role}start')})>{_REPETITIONS - 0.5})"

    def _follow(self, role: str, net: str, low: float, high: float) -> None:
        """How far PR1 or MODE has passed its threshold in an operating point, from 0 to 1.

        The solver often finds an operating point only in small changes of the circuit, and has to follow this level then.
        If the load pulls the pin across its threshold, the only solution lies between 0 and 1. The run is refused by
        name for it. As a function of the signal the step is too steep for the solver. Signal and level are therefore
        functions of a third variable: 0 up to 1, from there to 2 the way across the threshold, then 1.
        """
        node, signal = self._node(f"{role}start"), self._volts(net)
        leaves, arrives = (low + share * _AT_START * _slack(low, high) for share in (0.75, 1.25))
        way = f"v({node})"
        self._lines.append(
            f"b{node} 0 {node} i=time>0 ? -{way} : {signal}-({way}<1 ? {leaves:.17g}+{low / 100:.17g}*({way}-1)"
            f" : ({way}<2 ? {leaves:.17g}+{arrives - leaves:.17g}*({way}-1) : {arrives:.17g}+{low:.17g}*({way}-2)))")
        self._settled[role] = f"min(max({way}-1,0),1)"
        self._between.append(_all(f"({way}>1)", f"({way}<2)"))

    def _engage(self, path: int, chosen: str) -> None:
        """Decide whether a path may turn on or stay on, and time both."""
        p, engaged, on = self._limits, self._is(f"engaged{path}"), self._is(f"on{path}")
        # An engaged path tolerates the output up to the blocking level above its input, any other one up to the
        # release level.
        above, low, high = f"v({self._output},{self._inputs[path]})", p["reverse_release"], p["reverse_blocking"]
        between = f"({engaged} ? {self._done(f'blocked{path}')} : 1)"
        blocked = self._decide(
            f"blocked{path}", f"!{chosen} ? 1 : {self._hysteresis(above, low, high, between)}",
            _any(f"!{chosen}", f"({above}>{low + _slack(low, high):.17g})"))
        # A path that conducts rides out reverse current. The response time ends when the current ends.
        rides_out = p["reverse_response"] - _OPENING * self._within_s
        reverse = self._state(f"reverse{path}", (f"{_all(on, blocked)} ? 1/{rides_out:.17g}"
                                                 f" : {self._at_once(f'reverse{path}', '0')}"), "0")
        last, own, other = (self._done(role) for role in (f"engaged{path}", f"on{path}", f"on{3 - path}"))
        ready = _all(chosen, f"!{blocked}", f"({other}<{_OPEN})", f"({own}<{_OPEN})")
        timer, empty = self._timer(path, ready, engaged)
        self._decide(
            f"engaged{path}",
            (f"!{_all(chosen, f'({other}<{_OPEN})')} ? 0 : ({blocked} ? ({_all(on, f'({reverse}<1)')} ? {last} : 0)"
             f" : ({_all(empty, f'({own}<{_OPEN})')} ? 1 : {last}))"),
            _all(chosen, f"!{blocked}"))
        self._decide(f"on{path}", _all(engaged, f"({timer}>=1)"), engaged, _GATE_FACTOR * self._within_s)
        offset = f"({own}-{_OPEN})"
        travel = f"({offset}/{1 - 2 * _OPEN:g})"
        gate = f"({offset}<=0 ? 0 : ({travel}>=1 ? 1 : {travel}^2*(3-2*{travel})))"
        self._function(f"gate{path}", gate)
        # In a long step the output can pass its input by the error that the solver allows, and across a few milliohms
        # that is a current which the circuit cannot produce. Nothing else reads this decision: it only makes the solver
        # repeat such a step in shorter ones. A real crossing remains there, and a false one becomes small.
        crossing = self._hysteresis(above, 0, _BACKWARDS_V, self._done(f"backwards{path}"))
        self._decide(f"backwards{path}", f"{on} ? {crossing} : 0", "0")

    def _timer(self, path: int, ready: str, engaged: str) -> tuple[str, str]:
        """Time a full passage even when a short interruption leaves a signed charge behind."""
        # Allow a quarter of a decision for the last part of a discharge. The unscaled
        # timer takes fourteen lags; longer delays have more room for a scaled timer.
        reset_s = self._within_s / 64
        # A small residual on a slow timer can still be many decision times. Store enough
        # volts per delay that the empty band represents at most one reset lag.
        scale = max(1.0, _EMPTY * self._times.longest_switch / reset_s)
        role = f"timer{path}" if scale == 1 else f"charge{path}"
        charge = f"v({self._node(role)})"
        # Trap can jump back and forth across the empty band in long steps. Watching only
        # the magnitude misses those jumps as soon as the first decision has settled.
        self._decide(f"clearing{path}", _all(ready, f"!{engaged}", f"({charge}>={_EMPTY})"), "0", 4 * reset_s)
        self._decide(f"returning{path}", _all(ready, f"!{engaged}", f"({charge}<=-{_EMPTY})"), "0", 4 * reset_s)
        delay = self._times.switchover(self._volts(self._inputs[path]))
        rest = str(scale * _FINISHED)
        self._state(role, (f"{engaged} ? min({scale:.17g}/{delay},{self._at_once(role, rest)})"
                           f" : ({ready} ? -{charge}/{reset_s:.17g} : {self._at_once(role, '0')})"),
                    f"{engaged} ? {rest} : 0")
        phase = charge
        if scale > 1:
            phase = self._function(f"timer{path}", f"{charge}/{scale:.17g}")
            # At this resolution one wide gate step can cover the end of the delay and
            # the first current. Resolve the same crossing in one decision lag. This
            # observer only controls steps; it never enables the gate.
            self._decide(f"timed{path}", _all(engaged, f"({phase}>=1)"), engaged, self._within_s / 4)
        if "switchover_delay_1v8" in self._limits and self._times.shortest < self._times.longest_switch:
            self._sample_delay(path, delay, phase)
        return phase, f"(abs({charge})<{_EMPTY})"

    def _sample_delay(self, path: int, delay: str, phase: str) -> None:
        """Resolve changes of the TPS2116's rate while it times a transfer. The timer and gates never read these observers.

        Even on a linear ramp of D, integrating 1/D on a coarse grid finishes early. Its relative quadrature
        error is of order (ΔD/D)². A turn in log D makes the solver shorten steps for relative changes of D,
        in either direction. Two projections keep it watching where either one turns around. Their lags let
        the solver cross an abrupt change without resolving every intermediate voltage.
        """
        width, longest = self._within_s, self._times.longest_switch
        # Aim for an error below one decision at the logarithmic centre of the table. This is a sampling
        # estimate, not a bound: a step spanning whole turns can hide a change.
        centre = math.sqrt(self._times.shortest * longest)
        radians = math.sqrt(centre / width)
        # Fade over the last decision width instead of locating the instant when a lagging average
        # catches up with a stationary supply. A change of one width already needs full resolution.
        level = self._function(f"delay{path}", f"{delay}/{centre:.17g}")
        average = f"average{path}"
        past = self._state(average, f"({level}-v({self._node(average)}))/{centre:.17g}", level)
        normalized = f"max({level},{self._times.shortest / centre:.17g})"
        # Arm with the engagement decision. At its midpoint the clock starts and the full range is
        # available. The end of a moving interval still has to be resolved in one decision lag.
        varying = f"varying{path}"
        arming = f"min(2*{self._done(f'engaged{path}')},1)"
        timing = f"({phase}<1)"
        # A square has zero slope at rest. An absolute value can magnify rounding by centre/width
        # even on a constant input, costing steps throughout the delay.
        motion = f"(({level}-{past})*{centre / width:.17g})^2"
        self._decide(varying, f"{timing} ? min({motion},{arming}) : 0", "0", width / 4)
        active = _all(self._is(f"engaged{path}"), timing)
        angle = self._function(f"angle{path}", f"{active} ? {radians:.17g}*ln({normalized}) : 0")
        for projection in ("sin", "cos"):
            # Returning angle at ±0 for sin preserves signed zero and the unit slope at zero.
            wave = f"({angle} ? {projection}({angle}) : {angle})" if projection == "sin" else f"{projection}({angle})"
            target = f"0.5+0.5*{self._done(varying)}*{wave}"
            self._decide(f"{projection}{path}", target, "0.5", width / 2)

    def _warm_start(self, conducting: str, output: str) -> str:
        """Remember the last accepted rail choice before either gate conducts, through the whole turn-off."""
        # An outgoing gate can still be moving even with zero current. Only a fresh timer well into
        # its delay may write the choice. Keep sampling until the very last step with both gates open.
        timing = _any(*(_all(self._is(f"engaged{path}"), f"(v({self._node(f'timer{path}')})>=0.5)")
                        for path in self._inputs))
        sample = self._function("sample", _all(f"!{conducting}", timing))
        charged = f"({output}>={self._limits['restart_voltage']:.17g})"
        # Keep steps short as the unpowered rail discharges through the threshold. Arm this
        # observer while conducting, then follow only the first fall, not every ripple.
        # Only during sampling can either crossing change the choice or make it uncertain.
        node, shared = self._node("charged"), self._node("reference")
        watch = _any(conducting, _all(charged, _any(sample, self._is("charged"))))
        self._lines += decision(node, shared, watch, self._within_s, _any(conducting, charged))
        self._lines += doubt(node, shared, self._within_s, f"{sample} ? {charged} : {held(node)}")
        warm, control = self._node("warm"), self._node("restart")
        initial = "1m" if self._output_held else "-1m"
        # In its hold band ngspice's current-controlled switch uses the last accepted state.
        # A voltage-controlled switch can instead keep a trial value from a Newton iteration.
        # The sense source is local to this bit, not in either power path.
        self._lines += [
            f"b{control} 0 {control} i=time>0 ? ({sample} ? ({charged} ? -1m : 1m) : 0) : {initial}",
            f"v{control} {control} 0 0",
            f".model {warm} csw(ron=1 roff=1e12 it=0 ih=0.5m)",
            f"w{warm} {warm} 0 v{control} {warm}",
            f"i{warm} 0 {warm} 10u",
            f"r{warm} {warm} 0 1meg",
        ]
        return self._is("warm")

    def _soft_start(self) -> None:
        """Cold start: up to zero the lead, then the output ceiling as a share of the input."""
        first, second = self._inputs.values()
        ramp, output = f"v({self._node('ramp')})", self._volts(self._output)
        # The input of the conducting path. Comparing two open paths would follow numerical noise.
        supply = self._function("supply", f"{self._volts(second)}+v({first},{second})*{self._done('on1')}")
        # During the gap the ramp resets irrespective of the rail. A warm handover bypasses
        # the ramp; it cannot leave a half-reset ramp if the rail falls just as the gate opens.
        conducting = _any(f"({self._done('on1')}>={_OPEN})", f"({self._done('on2')}>={_OPEN})")
        warm = self._warm_start(conducting, output)
        cold = _all(conducting, f"!{warm}")
        reset = f"{self._times.ramp_start:.17g}"
        if self._times.ramp_start > -1:
            # A short lead is the negative part of the same line. Switching away
            # from 1/lead after crossing zero could skip most of the ramp in one step.
            self._decide("rises", _all(cold, f"({ramp}>=0)"))
            climb = f"1/{self._times.ramp(supply)}"
            # At zero the first current depends on tiny increments of this line.
            # Against the large decision reference they can round away in the charge.
            reference_node = "0"
        else:
            rises = self._decide("rises", f"{ramp}>=0")
            climb = f"({rises} ? 1/{self._times.ramp(supply)} : 1/{self._times.lead(supply)})"
            reference_node = self._node("reference")
        self._decide("finished", f"{ramp}>=1")
        at_start = reset
        if self._output_held:
            stands = f"({output}<={_DISCHARGED_V:g} ? {reset} : min({output}/{supply},{_FINISHED}))"
            at_start = f"({conducting} ? {stands} : {reset})"
        rate = (f"{cold} ? min({climb},{self._at_once('ramp', str(_FINISHED))})"
                f" : {self._at_once('ramp', reset)}")
        self._lines += state(self._node("ramp"), reference_node, rate, at_start)

    def _probe(self, path: int) -> str:
        return f"v{'primary' if path == 1 else 'secondary'}z{self._index}"

    def _conduct(self, path: int) -> None:
        supply, amperes = self._inputs[path], self._node(f"amperes{path}")
        drop = f"v({supply},{self._output})"
        ramp = f"v({self._node('ramp')})"
        ceiling = f"({ramp}<=0 ? 0 : ({ramp}>=1 ? 1 : {ramp}))"
        below_ceiling = self._function(f"head{path}", f"{drop}-(1-{ceiling})*{self._volts(supply)}")
        # A ramp limits forward current. Only the actual pin voltage can drive reverse current.
        starting = f"max({below_ceiling},0)+{self._moved('finished')}*min({drop},0)"
        running = f"v({self._node(f'gate{path}')})*({self._is('warm')} ? {drop} : {starting})"
        # The operating point describes settled supplies, without the gates in between.
        resistance = f"{self._limits['on_resistance']:.17g}"
        current = f"time>0 ? ({running})/{resistance} : ({self._at_rest(path, drop)})/{resistance}"
        # The current is measured beside the path. A 0 V source within the path would also collect the rounding
        # errors of all capacitor currents at its input, and the solver would stop at a short step.
        self._lines += [
            f"b{self._node(f'path{path}')} {supply} {self._output} i={current}",
            f"b{amperes} 0 {amperes} i={current}",
            f"{self._probe(path)} {amperes} 0 0",
        ]

    def _at_rest(self, path: int, drop: str) -> str:
        """What drives a path in an operating point: nothing but the input that starts, and only forwards."""
        if self._output_held:
            return "0"
        valid, high, manual, second = (self._settled[role] for role in (f"valid{path}", "high", "manual", "second"))
        chosen = (f"({manual}*{high}+(1-{manual})*(1-{high})*(1-{second}))" if path == 1 else
                  f"(1-{high})*({manual}+(1-{manual})*{second})")
        return f"{valid}*{chosen}*max({drop},0)"


_TPS2116 = "TI TPS2116 datasheet SLVSFG1A, https://www.ti.com/lit/ds/symlink/tps2116.pdf"
_E2E = ("https://e2e.ti.com/support/power-management-group/power-management/f/power-management-forum/"
        "1158888/tps2116-hysteresis-of-the-vref-comparator")
_TPS2116_LIMITS = {
    "on_resistance": Limit(None, 0.040, 0.059, "ohm", f"{_TPS2116} section 6.5, 3.3 V input"),
    "priority_reference": Limit(0.92, 1.0, 1.08, "V", f"{_TPS2116} section 6.5"),
    "switchover_delay": Limit(None, 6.2e-6, None, "s", f"{_TPS2116} section 6.6, 3.3 V inputs"),
    "switchover_delay_1v8": Limit(None, 17.7e-6, None, "s", f"{_TPS2116} section 6.6, 1.8 V inputs"),
    "switchover_delay_5v": Limit(None, 8e-6, None, "s", f"{_TPS2116} section 6.6, 5 V inputs"),
    "reverse_blocking": Limit(None, 0.042, 0.070, "V", f"{_TPS2116} section 6.5, rising threshold"),
    "reverse_release": Limit(None, 0.017, 0.040, "V", f"{_TPS2116} section 6.5, falling threshold"),
    "reverse_response": Limit(None, 2e-6, None, "s", f"{_TPS2116} section 6.5, output 1 V above the input"),
}
_INFERRED_MARGIN = ("Inferred, not a published limit: SLVSFG1A section 6.5 tests with VIN1 > VIN2 + 0.1 V and "
                    f"VIN2 > VIN1 + 0.2 V, and TI's forum quotes around 100 and 200 mV ({_E2E}).")
_TPS2116_ASSUMPTIONS = {
    "priority_hysteresis": Assumption(1e-4, 0.004, 0.004, "V", (
        f"TI states that PR1 has no hysteresis ({_E2E}). The model needs a band, or a level at the threshold would follow the "
        "solver's error. 4 mV are 0.4 % of the reference: four times the solver's default tolerance at 1 V, and far below the "
        "spread of 0.92 to 1.08 V. But they hide chatter: an input that lifts PR1 by less than that when it loses the load "
        "changes once here, and may chatter in the real part. Declare 1e-4 V, the smallest value, to see it.")),
    "uvlo": Assumption(1.6, 1.6, 1.6, "V", (
        "The minimum recommended input and the valid level of the truth table; TI publishes no threshold.")),
    "uvlo_hysteresis": Assumption(0.05, 0.05, 0.05, "V", "Not published."),
    "input1_margin": Assumption(0.1, 0.1, 0.1, "V", _INFERRED_MARGIN),
    "input2_margin": Assumption(0.2, 0.2, 0.2, "V", _INFERRED_MARGIN),
}
# Typical delay and 10-90 % rise of a cold start at 1.8, 3.3 and 5 V.
_TPS2116_STARTUP_S = ((1.4e-3, 0.9e-3), (1.2e-3, 1.3e-3), (1.0e-3, 1.7e-3))
_TPS2116_FIXED = {
    "startup_delay": Limit(None, 1.2e-3, None, "s", f"{_TPS2116} section 6.6: 1.4, 1.2 and 1.0 ms at 1.8, 3.3 and 5 V"),
    "startup_rise": Limit(None, 1.3e-3, None, "s", f"{_TPS2116} section 6.6: 0.9, 1.3 and 1.7 ms at 1.8, 3.3 and 5 V"),
    "restart_voltage": Limit(None, 1.0, None, "V", f"{_TPS2116} section 7.3.2"),
}
_TRANSFER_LIMITATIONS = [
    ("Every turn-on takes the whole switchover delay. Before that, an open path waits until the output has fallen "
     "to reverse_release above its input. After a transfer to a lower input the output therefore drops below that "
     "input or, with a light load, feeds a short reverse current into it."),
    ("Between the MODE limits the last mode holds. With MODE high, a low PR1 selects IN2 even when it is absent, "
     "which turns both paths off."),
    ("From the start of its delay on, a path tolerates the output up to reverse_blocking above its input. An output held "
     "just below that feeds the input for as long as it lasts. Above it a conducting path opens after reverse_response. "
     "Resistance alone limits that current and the inrush after a transfer to a higher input."),
    ("An interruption shorter than 1 % of the shortest declared time, at most 0.1 µs, may be overlooked. That is an "
     "assumption: no response time is published. An input that crosses its threshold repeatedly makes the load chatter, "
     "and the pace of that is indicative only."),
    ("Right after a transfer to a higher input the solver's error for the output can show as a false reverse current, because "
     "the path has only a few milliohms. An output that nothing lifts above the input cannot drive a current back, whatever a "
     "run shows. A current is resolved once its peak and a late value stay the same with a finer reltol and a smaller "
     "max_step_s. Until then a real one changes too."),
    "No current limit, thermal shutdown, ST output, supply current, or device reset after a fast input collapse.",
    ("At time zero a level inside a band counts as above it, and one exactly at a threshold has passed it. In "
     "highest-input mode a run starts on IN1 if that can keep the load, otherwise on IN2. An operating point has no "
     "reverse current, so a start is settled for one switch per output only."),
    ("Assumption: the part compares its inputs all the time, also while MODE or PR1 decide, and the last result counts once "
     "MODE and PR1 are both low. The first result is IN1 for two valid inputs within the margins at time zero. It can change "
     "before it counts. With MODE low and PR1 high both paths are off."),
]


def _context(part: Element, parts: list[Element], corner: dict) -> dict:
    """Whether initial_v declares the voltage of the output, which then holds it at the operating point."""
    outputs = {node for terminal, node in zip(part.manifest["terminals"], part.nodes, strict=True)
               if terminal.startswith("out")}
    return {"output_held": not outputs.isdisjoint(corner.get("held_nodes", ()))}


def _guards(part: Element, index: int) -> list[dict]:
    """Refuse a start on a threshold, and a run whose steps do not show what a pin does."""
    return [*(doubt_guard(part.ref, f"mux{role}z{index}", pin) for role, pin in _ABOUT_PINS.items()),
            {"quantity": f"v(muxunsettledz{index})", "limit": 0.5, "message": f"THRESHOLD: {part.ref}: {_UNSETTLED}"}]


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
        "digest": "d6b3b6f60da93d1e9690e849048721f8c6492773fb4a23929704cca1fc4466bb",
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

    context = staticmethod(_context)
    guards = staticmethod(_guards)

    @staticmethod
    def emit(part: Element, index: int, fault: str | None, *, output_held: bool = False) -> list[str]:
        if fault is not None:
            raise ValueError("unsupported power mux fault")
        PowerMux.validate(part.parameters)
        p = part.parameters
        lead, ramp = _startup(p["startup_delay"], p["startup_rise"])
        delay = p["switchover_delay"]
        # The difference that gives the lead can approach zero without any declared
        # time being short. It must not set the pace of every switching decision.
        shortest = min(delay, p["startup_delay"], p["startup_rise"])
        times = _Times(_constant(delay), _constant(lead), _constant(ramp), shortest, delay, max(-1.0, -lead / ramp))
        return _BreakBeforeMake(index, part.nodes, p, times, output_held=output_held).emit()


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
        ("The wait for reverse_release followed by the whole delay is this model's reading of SLVSFG1A section 7.6.1, which "
         "names no threshold for a path that has not conducted. TI's PSpice model connects earlier."),
    ]
    # Manifest text participates in the pinned digests.
    VERSIONS: ClassVar[dict[str, dict]] = {
        "1": {
            "known_fault": ("It has no gap between the inputs and no soft start: a transfer between two 3.3 V inputs with 0.5 A "
                            "and 47 uF shows no dip instead of 67 mV, and connecting 3.3 V to an empty output can draw "
                            "66 A instead of 0.13 A."),
            "cured_by": "3",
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
            "known_fault": ("It has no gap between the inputs: a transfer between two 3.3 V inputs with 0.5 A and 47 uF shows no dip "
                            "instead of 67 mV. An output that `initial_v` declares empty can skip its soft start, with 80 A "
                            "instead of 0.13 A."),
            "cured_by": "3",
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
            "digest": "c4ddc197f9a0a5b9aab05fe461431f79e4e92e4010775cde3bbf73b75d7580c7",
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

    context = staticmethod(_context)

    @staticmethod
    def guards(part: Element, index: int) -> list[dict]:
        return _guards(part, index) if part.manifest["version"] == "3" else []

    @staticmethod
    def emit(part: Element, index: int, fault: str | None, *, output_held: bool = False) -> list[str]:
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
        times = _Times(_published(*delays), _published(*leads), _published(*ramps), min(delays), max(delays))
        limits = {**p, "mode_low": _MODE_LOW_MAX_V, "mode_high": _MODE_HIGH_MIN_V,
                  "restart_voltage": _TPS2116_FIXED["restart_voltage"].typ}
        *nodes, second_output = part.nodes
        lines = _BreakBeforeMake(index, tuple(nodes), limits, times, output_held=output_held).emit()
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
