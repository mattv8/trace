"""Controller shared by the switching and averaged peak-current-mode step-down models.

Both forms read one declared parameter set, so a board can be solved cycle by cycle over a short
window and as its average over seconds with the same regulator. Values are in SI units and
currents refer to the inductor. The inductor, capacitors, divider and feed-forward capacitor are
circuit parts, never parameters.
"""

import math
from dataclasses import dataclass
from typing import NamedTuple

from ..connectivity import Element
from .decisions import decision, held, reference, yes

PEAK_LIMIT = (
    "peak_limit holds for a very short on-time. The slope compensation lowers it by slope_compensation times the on-time, by "
    "one switching period of it at most. A real part may keep a fixed limit up to a duty cycle of about 35%.")
INTERRUPTIONS = (
    "The enable and undervoltage comparators see their pins through a filter of 1 us, an assumption. They overlook an "
    "interruption that ends before the filter has fallen to the threshold, which takes 1.5 us from 5 V to 1.1 V. Any other "
    "stop starts the whole soft start again. The count to hiccup_delay goes back with a time constant of a tenth of it, "
    "also an assumption: an interruption of half that time or more starts it from zero.")
DEFAULTS = {
    "switching_frequency": 500e3,
    "reference": 0.8,
    "amplifier_gm": 200e-6,
    "amplifier_resistance": 5e6,
    "compensation_resistance": 20e3,
    "compensation_capacitance": 1.5e-9,
    "compensation_hf_capacitance": 10e-12,
    "current_gain": 10.0,
    "slope_compensation": 1e6,
    "peak_limit": 6.0,
    "valley_limit": 4.5,
    "minimum_peak": 0.6,
    "zero_cross": 0.05,
    "light_load_rise": 0.005,
    "forced_pwm": 0.0,
    "high_resistance": 0.04,
    "low_resistance": 0.02,
    "diode_voltage": 0.7,
    "dead_time": 20e-9,
    "minimum_on": 80e-9,
    "minimum_off": 100e-9,
    "maximum_on": 10e-6,
    "soft_start": 2e-3,
    "uvlo_rising": 4.0,
    "uvlo_falling": 3.6,
    "enable_rising": 1.2,
    "enable_falling": 1.1,
    "quiescent": 100e-6,
    "shutdown": 2e-6,
    "overlap_time": 10e-9,
    "switch_capacitance": 200e-12,
    "gate_charge": 10e-9,
    "short_circuit_voltage": 0.0,
    "hiccup_delay": 1e-3,
    "hiccup_on": 10e-3,
    "hiccup_off": 50e-3,
}
_BOUNDS = {
    "switching_frequency": (20e3, 5e6),
    "reference": (0.1, 5),
    "amplifier_gm": (1e-8, 1),
    "amplifier_resistance": (1e3, 1e12),
    "compensation_resistance": (1, 1e9),
    "compensation_capacitance": (1e-13, 1e-3),
    "compensation_hf_capacitance": (1e-16, 1e-3),
    "current_gain": (1e-3, 1e3),
    "slope_compensation": (1, 1e9),
    "peak_limit": (0.01, 100),
    "valley_limit": (0.01, 100),
    "minimum_peak": (1e-4, 100),
    "zero_cross": (1e-5, 10),
    "light_load_rise": (1e-4, 0.1),
    "forced_pwm": (0, 1),
    "high_resistance": (1e-4, 10),
    "low_resistance": (1e-4, 10),
    "diode_voltage": (0.1, 2),
    "dead_time": (1e-9, 1e-6),
    "minimum_on": (1e-9, 1e-5),
    "minimum_off": (1e-9, 1e-5),
    "maximum_on": (1e-8, 1e-3),
    "soft_start": (1e-5, 1),
    "uvlo_rising": (0.1, 100),
    "uvlo_falling": (0.1, 100),
    "enable_rising": (0.01, 100),
    "enable_falling": (0.01, 100),
    "quiescent": (1e-9, 0.1),
    "shutdown": (1e-12, 0.1),
    "overlap_time": (1e-12, 1e-6),
    "switch_capacitance": (1e-15, 1e-7),
    "gate_charge": (1e-12, 1e-6),
    "short_circuit_voltage": (0, 5),
    "hiccup_delay": (1e-6, 10),
    "hiccup_on": (1e-6, 10),
    "hiccup_off": (1e-6, 10),
    "initial_load": (0, 100),
    "slope_recovery": (0, 1e5),
    "slope_after_period": (0, 1),
}
_ORDERED = (
    ("uvlo_falling", "uvlo_rising"),
    ("enable_falling", "enable_rising"),
    ("minimum_peak", "peak_limit"),
    ("valley_limit", "peak_limit"),
    ("zero_cross", "minimum_peak"),
    ("dead_time", "minimum_on"),
    ("minimum_on", "maximum_on"),
    ("short_circuit_voltage", "reference"),
)
IDLE_COMMAND = 0.9  # Parks the command just below the light-load peak while pulses are skipped.
_FORCED_FROM = 0.999  # Of the soft start, which ends 1.3 % of its time later than a straight ramp would.
_CLAMP_STIFFNESS = 1000.0
_FIRST_STEP_S = 1e-6  # Of a run at most. A much shorter one gives the solver an unfortunate order of its equations.
_STOP_SEEN_S = 0.4e-6  # A stop that lasts this long is noticed, and it reaches the averaged power stage within this time.
_RESET_S = 1e-7
_LEFTOVER = 0.01  # A stop lasts until its states are this close to empty, as a share of their full range.
# A switch that watches the reset sees the level this much larger, against a threshold just below empty.
_RESET_GAIN, _EMPTY_V = 1000.0, -0.02
_ROLLOFF_OHM = 1e3
_SETTLED_SHARE = 0.95  # An output that starts within 5% of its set point belongs to a converter that has settled.
_BIAS_LOAD_A = 1000
_BASE_V = -1.0  # Of the slow states, so that an empty one has a charge too: the solver allows an error in proportion to it.
# A control step below 50 mV never makes ngspice shorten the time step of a switch.
_SET, _CLEAR, _HOLD = "0.02", "-0.02", "0"


class Pins(NamedTuple):
    """Solver nodes of the converter's functional pins."""

    vin: str
    ground: str
    enable: str
    feedback: str
    switch: str


@dataclass(frozen=True)
class Scope:
    """Internal names and voltages of one converter instance.

    Pins and power nodes are measured against the ground pin, which may sit at any voltage. Control
    nodes refer to node 0 of the circuit, so their start values hold wherever the ground pin is.
    """

    index: int
    ground: str

    def name(self, label: str) -> str:
        return f"buck{label}z{self.index}"

    def volts(self, node: str) -> str:
        """Voltage of a pin or power node."""
        return f"v({node},{self.ground})"

    def power(self, label: str) -> str:
        """Voltage of an internal power node."""
        return self.volts(self.name(label))

    def state(self, label: str) -> str:
        """Voltage of an internal control node."""
        return f"v({self.name(label)})"

    def current(self, observable: str) -> str:
        """Current through one of the converter's observable branches."""
        return f"i(v{observable}z{self.index})"

    def comparator(self, label: str, node: str, *, rising: float, falling: float) -> list[str]:
        """1 while a power node is above the rising threshold, 0 below the falling one, in between the last accepted value.

        A switch with ordinary hysteresis remembers every solver iterate, also one that is discarded
        a moment later. The converter would then stop for no visible reason. With negative hysteresis
        ngspice starts from the last accepted time point instead. Such a switch changes as soon as its
        control enters the band between the thresholds, so inside the band it is the opposite of the output.
        """
        output, memory, control = self.name(label), self.name(f"{label}m"), self.volts(node)
        return [
            f"s{memory} {self.name('one')} {memory} {node} {self.ground} {memory}",
            (f".model {memory} sw(ron=1 roff=1e12 vt={number((rising + falling) / 2)}"
             f" vh={number((falling - rising) / 2)})"),
            f"r{memory} {memory} 0 1meg",
            (f"b{output} {output} 0 v={control}>{number(rising)} ? 1 :"
             f" ({control}<{number(falling)} ? 0 : (v({memory})>0.5 ? 0 : 1))"),
        ]

    def bias(self, label: str, volts: float) -> list[str]:
        """A constant voltage behind capacitors.

        The solver tests the current of a voltage source. That of this one is only the rounding of the capacitors, which in
        short steps never passes as solved. The constant load makes the test refer to a large current.
        """
        node = self.name(label)
        return [f"v{node} {node} 0 {volts}", f"i{node} {node} 0 {_BIAS_LOAD_A}"]

    def guard(self, label: str, node: str, threshold: float, reference: str = "0") -> list[str]:
        """An unconnected switch that makes the solver step finely where a node crosses a threshold."""
        name = self.name(f"g{label}")
        return [
            f"s{name} 0 0 {node} {reference} {name}",
            f".model {name} sw(ron=1e12 roff=1e12 vt={number(threshold)} vh=0)",
        ]

    def latch(self, label: str, *, high: str, low: str) -> list[str]:
        """One bit of fast memory: `high` may clear it while it is 1 and `low` may set it while it is 0.

        For the pulse logic of the switching form. Memory lives in the hysteresis of a switch, so a
        flip takes effect in the time step that detects it, and the small steps there keep every
        iterate close to the solution.
        """
        node, control = self.name(label), self.name(f"{label}x")
        return [
            (f"b{control} {control} 0 v={self.state(label)}>0.5 ? (({high}) ? {_CLEAR} : {_HOLD})"
            f" : (({low}) ? {_SET} : {_HOLD})"),
            f"s{node} {self.name('one')} {node} {control} 0 {self.name('hold')}",
            f"r{node} {node} 0 1meg",
        ]


def number(value: float) -> str:
    return f"{value:.17g}"


def validate(parameters: dict) -> None:
    for name, value in parameters.items():
        if name not in _BOUNDS or isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"invalid converter parameter: {name}")
        low, high = _BOUNDS[name]
        if not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f"invalid converter parameter: {name}")
    p = DEFAULTS | parameters
    if p["forced_pwm"] not in (0, 1):
        raise ValueError("invalid converter parameter: forced_pwm")
    for smaller, larger in _ORDERED:
        if p[smaller] >= p[larger]:
            raise ValueError(f"converter {smaller} must be below {larger}")
    if 0 < p.get("slope_recovery", 0.0) < 1:
        raise ValueError("converter slope_recovery counts pulses: declare 0 or at least 1")
    if rise_delay(p) >= p["minimum_off"]:
        raise ValueError("converter dead and overlap times must fit in the minimum off-time")
    if p["minimum_on"] + p["minimum_off"] >= period(p):
        raise ValueError("converter minimum on and off times must fit in one period")


def period(p: dict) -> float:
    return 1 / p["switching_frequency"]


def maximum_duty(p: dict) -> float:
    """Duty cycle left when the on-time stretches in dropout.

    The on- and off-times are those of the switch pin, so together they make up one period. TI defines
    them the same way: FMIN = 1 / (tON-MAX + tOFF-MIN), SNVSBD7B section 6.8, note 2.
    """
    return p["maximum_on"] / (p["maximum_on"] + p["minimum_off"])


def rise_delay(p: dict) -> float:
    """From the request of a pulse until the switch pin rises: dead time, then the current commutates."""
    return p["dead_time"] + p["overlap_time"]


def pulse_lead(p: dict) -> float:
    """That delay as a share of the period. The slope compensation starts with the request, the current ramp only after it."""
    return rise_delay(p) / period(p)


def reverse_limit(p: dict) -> float:
    """The most negative inductor current in forced PWM, where the low side turns off until the next clock.

    The frequency is held at light load by a limited reverse current (TI SNVSBB6C section 7.4.3.3, LMR36506). Half of
    the peak limit is an assumption; that part has 0.7 A. So are pulses of the minimum on-time while the output is too
    high, when it may lower its frequency.
    """
    return -0.5 * p["peak_limit"]


def forced(scope: Scope) -> str:
    """True once soft start has finished, which is when forced PWM begins.

    Until then the converter works with diode emulation, so a start does not discharge an output that is already charged.
    """
    return yes(scope.name("regular"))


def forced_share(scope: Scope) -> str:
    """The same from 0 to 1 with rounded edges, for the averaged power stage and the amplifier."""
    return held(scope.name("regular"))


def recovers(p: dict) -> bool:
    """Whether the command gets back what the slope compensation took off in earlier pulses."""
    return p.get("slope_recovery", 0.0) > 0


def counts_on_time(p: dict) -> bool:
    """Whether the peak limit depends on how long a pulse really lasts, also in dropout, where it outlasts the period."""
    return recovers(p) or p.get("slope_after_period", 0.0) > 0


def returned_at_start(scope: Scope, pins: Pins, output: str | None) -> str:
    """The share of the ramp that a run with a declared output starts with, in periods.

    A settled output tells how long the pulses were. A converter that starts from rest had none.
    """
    if output is None:
        return "0"
    return f"({_settled(scope)} ? min(max({scope.volts(output)}/max({scope.volts(pins.vin)},1m),0),1) : 0)"


def output_node(switch: str, parts: list[Element], corner: dict) -> str | None:
    """The far end of the only unfaulted inductor at the switch pin, or None when it is ambiguous."""
    outputs = []
    for inductor in parts:
        if inductor.kind != "inductor" or inductor.ref in corner.get("faults", {}):
            continue
        first, second = inductor.nodes
        if first != second and switch in inductor.nodes:
            outputs.append(second if first == switch else first)
    return outputs[0] if len(outputs) == 1 else None


def highest_command(p: dict) -> float:
    """Amplifier output that commands the peak current limit."""
    return p["peak_limit"] / p["current_gain"]


def controller_lines(scope: Scope, pins: Pins, p: dict, *, starts_cold: bool) -> list[str]:
    """Supply and enable supervision, soft start, error amplifier and short-circuit restart.

    The power stage reads the nodes `run` (0 or 1), `ss` (0 to 1), `amp`, the amplifier output, and
    `cmp`, the command that follows it. `running_share` is the run signal with rounded edges. For the
    restart it drives `limited`, which rises to 1 while the current limit holds the output down.

    A run begins with the settled state of its operating point. With `starts_cold` the voltages at
    the pins are all that is known of the past. Soft start then stands where the output is, and the
    amplifier has not integrated an error yet.
    """
    return [*reference(scope.name("shared"), min(_FIRST_STEP_S, _restart_seen_s(p))),
            *_supervision(scope, pins, p, starts_cold), *_soft_start(scope, pins, p, starts_cold), *_mode(scope, p),
            *_amplifier(scope, pins, p, starts_cold)]


def _supervision(scope: Scope, pins: Pins, p: dict, starts_cold: bool) -> list[str]:
    """The comparators, the restart, and one run signal for everything that a stop resets.

    A stop that is noticed lasts until all of that is empty, however short its cause was. What starts again therefore
    starts at its beginning.
    """
    one, run, stopped = (scope.name(label) for label in ("one", "run", "stopped"))
    causes = off = f"{scope.state('supplied')}*{scope.state('enabled')}<0.5"
    if p["short_circuit_voltage"]:
        causes += f" || {yes(scope.name('paused'))}"
    # A refused solver step can leave the node of a decision at the other end of its range, and the next one begins there.
    # No accepted step gets half way by that, so a decision may hold itself from its middle on, and from nowhere else.
    lasting = f"{yes(stopped)} && {_leftover(scope, p)}>{_LEFTOVER}"
    return [
        f"v{one} {one} 0 1",
        *scope.bias("base", _BASE_V),
        f".model {scope.name('hold')} sw(ron=1 roff=1e12 vt=0 vh=0.01)",
        *_pin_comparator(scope, "supplied", pins.vin, p["uvlo_rising"], p["uvlo_falling"]),
        *_pin_comparator(scope, "enabled", pins.enable, p["enable_rising"], p["enable_falling"]),
        *decision(stopped, scope.name("shared"), f"({causes} || ({lasting}) ? 1 : 0)", _STOP_SEEN_S, at_start=f"({off} ? 1 : 0)"),
        f"b{run} {run} 0 v={yes(stopped)} ? 0 : 1",
        *(_restart(scope, pins, p, starts_cold) if p["short_circuit_voltage"] else []),
    ]


def running_share(scope: Scope) -> str:
    """The run signal from 0 to 1 with edges that the solver resolves, for the averaged power stage."""
    return f"(1-{held(scope.name('stopped'))})"


def _leftover(scope: Scope, p: dict) -> str:
    """What the states that a stop resets still hold, as shares of their full range."""
    timers = ("ss", "active", "overload") if p["short_circuit_voltage"] else ("ss",)
    return f"({'+'.join(scope.state(label) for label in timers)}+abs({scope.state('ampx')})/{number(highest_command(p))})"


def _pin_comparator(scope: Scope, label: str, pin: str, rising: float, falling: float) -> list[str]:
    """A comparator at a pin, behind a filter of 1 us that ignores switching spikes. The filter takes no current from the pin."""
    sense = scope.name(f"{label}s")
    return [
        f"g{sense} {scope.ground} {sense} {pin} {scope.ground} 1m",
        f"r{sense} {sense} {scope.ground} 1k",
        f"c{sense} {sense} {scope.ground} 1n",
        *scope.comparator(label, sense, rising=rising, falling=falling),
        *scope.guard(f"{label}rise", sense, rising, scope.ground),
        *scope.guard(f"{label}fall", sense, falling, scope.ground),
    ]


def _restart(scope: Scope, pins: Pins, p: dict, starts_cold: bool) -> list[str]:
    """Pause for hiccup_off when the current limit leaves feedback below the trip voltage.

    A running converter stops after hiccup_delay of that. After a start it keeps on for hiccup_on,
    which gives it time to charge its output.
    """
    shorted = f"{scope.volts(pins.feedback)}<{number(p['short_circuit_voltage'])} && {scope.state('limited')}>0.5"
    short, paused, shared, seen_s = scope.name("short"), scope.name("paused"), scope.name("shared"), _restart_seen_s(p)
    trip, release = f"{scope.state('active')}>1 && {scope.state('overload')}>1", f"{scope.state('pause')}>1"
    # A settled converter started long ago. The ramp of any other one tells when.
    since_start = f"min({scope.state('ss')}*{number(p['soft_start'] / p['hiccup_on'])},1.1)"
    active = f"({_settled(scope)} ? 1.1 : {since_start})" if starts_cold else "1.1"
    return [
        # The converter stops once the pause holds itself, because that empties the timers which the trip reads.
        *decision(paused, shared, f"(({trip}) ? 1 : ({release} ? 0 : ({yes(paused)} ? 1 : 0)))", seen_s, at_start="0"),
        *elapsed(scope, "active", scope.state("run"), p["hiccup_on"], _RESET_S, start=f"{active}*{scope.state('run')}"),
        # This keeps the steps short where the overload begins or ends. The time counts the condition itself, because
        # visits that are too short for the decision add up as well.
        *decision(short, shared, f"({shorted} ? 1 : 0)", seen_s),
        # An overload that exists at time zero begins there.
        *elapsed(scope, "overload", f"({shorted} ? 1 : 0)", p["hiccup_delay"], p["hiccup_delay"] / 10, start="0", stops=True),
        # The next pause is at least hiccup_on away.
        *elapsed(scope, "pause", f"({yes(paused)} ? 1 : 0)", p["hiccup_off"], p["hiccup_on"] / 10, start="0"),
    ]


def _restart_seen_s(p: dict) -> float:
    """Within this time an overload counts, and a timer that has run out stops or starts the converter."""
    return min(p["hiccup_delay"], p["hiccup_on"], p["hiccup_off"]) / 200


def _settled(scope: Scope) -> str:
    return f"{scope.state('ss')}>{_SETTLED_SHARE}"


def elapsed(scope: Scope, label: str, condition: str, duration: float, reset: float, *, start: str,
            stops: bool = False) -> list[str]:
    """A timer that passes 1 V once the condition has held for the duration, and empties without it. `stops`: a stop empties it."""
    level = scope.state(label)
    charging = f"{condition}*min(max((1.1-{level})*10,0),1)/{number(duration)}"
    resetting = f"(1-{condition})*{level}/{number(reset)}"
    if stops:
        resetting += f"-(1-{scope.state('run')})*{level}/{_RESET_S}"
    return _state(scope, label, f"{charging}-{resetting}", start)


def _state(scope: Scope, label: str, rate: str, start: str) -> list[str]:
    """A slow state in volts: its rate per second, and its level at time zero.

    The rates saturate, which Newton's method cannot solve from a distance, so the operating point
    uses the starting level instead.
    """
    node = scope.name(label)
    return [
        f"c{node} {node} {scope.name('base')} 1u",
        f"b{node} 0 {node} i=time>0 ? 1u*({rate}) : 1m*({start}-v({node}))",
        f"r{node} {node} 0 1g",
    ]


def _soft_start(scope: Scope, pins: Pins, p: dict, starts_cold: bool) -> list[str]:
    level, run = scope.state("ss"), scope.state("run")
    rising = f"{run}*min(max((1-{level})*100,-1),1)/{number(p['soft_start'])}"
    reached = f"*min(max({scope.volts(pins.feedback)}/{number(p['reference'])},0),1)" if starts_cold else ""
    # The trapezoidal rule rings after a sudden reset, and the next ramp would start from the last swing.
    # A switch that watches the levels fall to zero makes the solver resolve the reset instead.
    emptied, falling = scope.name("emptied"), level + (f"+{scope.state('active')}" if p["short_circuit_voltage"] else "")
    return [*_state(scope, "ss", f"{rising}-(1-{run})*{level}/{_RESET_S}", f"{run}{reached}"),
            f"b{emptied} {emptied} 0 v={_RESET_GAIN}*({falling})",
            *scope.guard("emptied", emptied, _EMPTY_V)]


def _mode(scope: Scope, p: dict) -> list[str]:
    """One decision for both power stages: from when on forced PWM lets the current reverse."""
    if not p["forced_pwm"]:
        return []
    finished = f"({scope.state('ss')}>{_FORCED_FROM} ? 1 : 0)"
    return decision(scope.name("regular"), scope.name("shared"), finished, _STOP_SEEN_S)


def _amplifier(scope: Scope, pins: Pins, p: dict, starts_cold: bool) -> list[str]:
    """A transconductance amplifier with its compensation network, whose output stays between the least and the peak command.

    The network is lowered as two stages with the same response: one with the integrator and the zero,
    which has no capacitance at the amplifier's output, and behind it the roll-off. A clamp on a
    capacitance would make the output swing from end to end at every large step of the trapezoidal rule.
    """
    output, integrator, level, run = (scope.name("amp"), scope.name("ampx"), scope.state("amp"), scope.state("run"))
    resistance, capacitance, rolloff = _two_stages(p)
    highest = highest_command(p)
    idle = IDLE_COMMAND * p["minimum_peak"] / p["current_gain"]
    lowest, rest = number(idle), idle
    if p["forced_pwm"]:
        lowest, rest = f"({lowest}+{forced_share(scope)}*{number(reverse_limit(p) / p['current_gain'] - idle)})", 0.0
    error = f"({number(p['reference'])}*{scope.state('ss')}-{scope.volts(pins.feedback)})"
    clamp = number(_CLAMP_STIFFNESS / p["compensation_resistance"])
    current = (f"{run}*{number(p['amplifier_gm'])}*{error}"
               f"+{clamp}*(min(max({level},{lowest}),{number(highest)})-{level})-(1-{run})*{clamp}*{level}")
    if starts_cold:
        # A declared steady load belongs to a settled output. The command stands above it by half a ripple and by the ramp,
        # each about half of the minimum peak. A controller that gives the ramp back asks for the half ripple only.
        load, above = p.get("initial_load", 0.0), p["minimum_peak"] * (0.5 if recovers(p) else 1.0)
        steady = (load + above) / p["current_gain"] if load else rest
        start = f"{run}*({_settled(scope)} ? {number(steady)} : {number(rest)})"
        current = f"time>0 ? {current} : {clamp}*({start}-{level})"
    command = scope.name("cmp")
    return [
        f"b{output} 0 {output} i={current}",
        f"r{output} {output} 0 {number(p['amplifier_resistance'])}",
        f"r{integrator} {output} {integrator} {number(resistance)}",
        f"c{integrator} {integrator} 0 {number(capacitance)}",
        # A stop empties the integrator as well. Otherwise the next start would begin with the last command.
        f"b{integrator} {integrator} 0 i=(1-{run})*{number(capacitance / _RESET_S)}*v({integrator})",
        f"e{command} {command}x 0 {output} 0 1",
        f"r{command} {command}x {command} {_ROLLOFF_OHM}",
        f"c{command} {command} 0 {number(rolloff / _ROLLOFF_OHM)}",
    ]


def limit_demand(scope: Scope, p: dict) -> str:
    """From 0 to 1 as the amplifier asks for more than the peak limit, by up to 1% of the regulation error.

    A comparison would flip from one iterate to the next where both sides are equal, and never converge.
    """
    clamp = _CLAMP_STIFFNESS / p["compensation_resistance"]
    fully = 0.01 * p["amplifier_gm"] * p["reference"] / clamp
    return f"min(max(({scope.state('amp')}-{number(highest_command(p))})/{number(fully)},0),1)"


def _two_stages(p: dict) -> tuple[float, float, float]:
    """Resistance and capacitance of the first stage, and the time constant of the second.

    Together with the amplifier's output resistance they have the two poles and the zero of the
    declared network: a resistor and a capacitor in series, beside the roll-off capacitor.
    """
    zero = p["compensation_resistance"] * p["compensation_capacitance"]
    output = p["amplifier_resistance"]
    total = zero + output * (p["compensation_capacitance"] + p["compensation_hf_capacitance"])
    product = zero * output * p["compensation_hf_capacitance"]
    slow = (total + math.sqrt(total**2 - 4 * product)) / 2
    capacitance = (slow - zero) / output
    return zero / capacitance, capacitance, product / slow
