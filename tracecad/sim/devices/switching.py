"""Cycle-by-cycle synchronous step-down converter with peak current control.

A free-running clock requests one pulse per period. The pulse starts when the low side has been
on for the minimum time and the inductor current is below the valley limit and the command. It
ends when the current reaches the command less slope compensation, or after the maximum on-time.
An on-time that outlasts the period, a current above the valley limit and a pulse that would be
shorter than the minimum on-time all lower the frequency. At light load the low side stops at
zero current and pulses are skipped until the output needs one.

Solver notes. Each comparison that times an edge also drives an unconnected switch: ngspice
shortens its step as a switch nears its threshold, so edges land within about a nanosecond
without a tiny global step. A switch whose control jumps towards its threshold without crossing
it stalls the solver, so logic uses levels too small to trigger that step control.
"""

import math

from ..connectivity import Element
from .buck_controller import DEFAULTS as CONTROLLER
from .buck_controller import (
    INTERRUPTIONS,
    PEAK_LIMIT,
    Pins,
    Scope,
    controller_lines,
    forced,
    forced_share,
    limit_demand,
    number,
    period,
    recovers,
    returned_at_start,
    reverse_limit,
    rise_delay,
    validate,
)

TERMINALS = ("vin", "gnd", "en", "fb", "sw")
CURRENTS = ("input", "inductor")
FAULTS = ()
DEFAULTS = CONTROLLER | {"initial_load": 0.0}
LIMITATIONS = [
    "Behavioral switching approximation, not a manufacturer model or a measurement.",
    "The defaults describe no product. Declare the values of the actual converter and state their source.",
    ("For short windows: a run needs roughly 170 samples per switching period, so 100 000 recorded "
     "samples cover about 600 periods. Use the averaged form for longer transients."),
    ("Between pulses at light load the default trapezoidal integration can show the switch pin alternating around the "
     "output voltage while no current flows. Current and output are unaffected; gear integration avoids it."),
    ("The high side takes over the inductor current linearly within the overlap time, which sets the current slope "
     "behind an input capacitor's inductance. Switch-node ringing, package inductance, gate drive, EMI, thermal "
     "shutdown and self-heating are not modeled. Output-charge and gate losses are drawn from the input as charge."),
    PEAK_LIMIT,
    INTERRUPTIONS,
    "The model does not check voltage, current or temperature ratings.",
]
VERSIONS = {
    "1": {
        "digest": "dd0e9895031a18a4c545e7c057805824439730b0a922c3d9b1284f7ba798795a",
        "characterization": {"part": None, "facts": {}, "assumptions": {}},
        "effects": ["tran"],
    },
}
_PERCENT = 100.0
_CLOCK_EDGE_S = 5e-9
_TIMER_F = 1.5e-16
# The solver allows a charge an error in proportion to its size. Against this voltage a reset is a small change of a
# large charge, which no tolerance refuses. A timer needs no error control, because its current is constant.
_TIMER_BIAS_V = -1e6
_TIMER_LEAK_OHM = 5e12
_TIMER_LEAK_S = _TIMER_F * _TIMER_LEAK_OHM
# A reset near 1 ns is fast for the converter and slow enough not to ring with trapezoidal steps.
_TIMER_RESET_OHM = 6e6
_TIMER_RESET_S = _TIMER_F * _TIMER_RESET_OHM
_SHORTEST_S = 15e-9  # Leaves a ten-millionth of the longest time in a timer that restarts at the next edge.
_SENSE_BLANKING_S = 5e-9
_STRETCHED = 0.99  # A pulse of this share of the maximum on-time was ended by that time.
_OPEN_OHM = 1e8
_REST_S = 1e-5
_GUARD_V = 200.0  # Volts per peak-limit current: 50 mV, the solver's margin, is 1/4000 of the limit.
_THERMAL_V = 0.025865


def emit(part: Element, index: int, fault: str | None) -> list[str]:
    if fault is not None:
        raise ValueError("unsupported converter fault")
    validate(part.parameters)
    return switching_lines(index, Pins(*part.nodes), DEFAULTS | part.parameters)


def switching_lines(index: int, pins: Pins, p: dict, output: str | None = None) -> list[str]:
    """`output` is the far end of the inductor if its voltage is declared. It tells slope_recovery what the last pulses were like."""
    for name in ("minimum_on", "minimum_off"):
        if p[name] < _SHORTEST_S:
            raise ValueError(f"the switching form cannot time a converter {name} below {_SHORTEST_S * 1e9:.0f} ns")
    scope = Scope(index, pins.ground)
    return [
        # The stage is open while the operating point is solved, so that one says nothing about the past.
        *controller_lines(scope, pins, p, starts_cold=True),
        *_timing(scope, p),
        *(_returned_ramp(scope, pins, p, output) if recovers(p) else []),
        *_current_sense(scope, p),
        *_sequencer(scope, pins, p),
        *_current_limit(scope, p),
        *_power_stage(scope, pins, p),
    ]


def _reading(elapsed: float, p: dict, leak_s: float = _TIMER_LEAK_S) -> float:
    """What a timer shows this long after its release, in percent of the switching period.

    It starts at the voltage its current drops across the reset switch, and its leak slows it down.
    """
    kept = math.exp(-elapsed / leak_s)
    return _PERCENT * (leak_s * (1 - kept) + _TIMER_RESET_S * kept) / period(p)


def _after(elapsed: float, p: dict, leak_s: float = _TIMER_LEAK_S) -> str:
    return number(_reading(elapsed, p, leak_s))


def _lead_leak(p: dict) -> float:
    """The lead timer levels off here, so that a long pulse leaves nothing in it that could shift the next one."""
    return 2 * rise_delay(p)


def _clock_edge(p: dict) -> float:
    return min(_CLOCK_EDGE_S, period(p) / 100)


def _timing(scope: Scope, p: dict) -> list[str]:
    """The clock phase and four times in percent of a period.

    `on` and `lead` run from the request of a pulse. `top` runs from the moment the switch pin rises and `off` from the
    moment it falls, so the declared times hold at the pin, whatever pulse came before.
    """
    clock, high, one, upper = (scope.name(label) for label in ("clock", "high", "one", "upper"))
    cycle, edge = period(p), _clock_edge(p)
    return [
        *scope.bias("bias", _TIMER_BIAS_V),
        # The falling edge requests a pulse. It lies inside the period because ngspice can miss a
        # breakpoint that coincides with the period boundary. The negative delay starts mid-ramp,
        # so no pulse is requested while the operating point is being solved.
        (f"v{clock} {clock} 0 pulse(0 100 {number(-0.75 * cycle)} {number(cycle - 3 * edge)}"
        f" {number(edge)} {number(edge)} {number(cycle)})"),
        f".model {scope.name('reset')} sw(ron={_TIMER_RESET_OHM} roff=1e18 vt=0.5 vh=0)",
        *_timer(scope, "on", f"{one} {high}", p),
        *_timer(scope, "lead", f"{one} {high}", p, _lead_leak(p)),
        *_timer(scope, "top", f"{one} {upper}", p),
        *_timer(scope, "off", f"{upper} 0", p),
        *scope.guard("lead", scope.name("lead"), _reading(rise_delay(p), p, _lead_leak(p))),
        *scope.guard("top", scope.name("top"), _reading(p["minimum_on"], p)),
        *scope.guard("topmax", scope.name("top"), _reading(p["maximum_on"], p)),
        *scope.guard("off", scope.name("off"), _reading(p["minimum_off"] - rise_delay(p), p)),
        *scope.guard("offrise", scope.name("off"), _reading(p["minimum_off"], p)),
        f"s{scope.name('held')} {scope.name('on')} {scope.name('held')} {high} 0 {scope.name('follow')}",
        # As in a timer, this resistance keeps the rounding of the capacitor out of the source in front of it.
        f".model {scope.name('follow')} sw(ron={_TIMER_RESET_OHM} roff=1e18 vt=0.5 vh=0)",
        f"c{scope.name('held')} {scope.name('held')} {scope.name('bias')} {_TIMER_F}",
        f"r{scope.name('held')} {scope.name('held')} 0 {_TIMER_LEAK_OHM}",
    ]


def _timer(scope: Scope, label: str, reset_when: str, p: dict, leak_s: float = _TIMER_LEAK_S) -> list[str]:
    raw, scaled = scope.name(f"{label}raw"), scope.name(label)
    return [
        f"i{raw} 0 {raw} {number(_TIMER_F / period(p))}",
        f"c{raw} {raw} {scope.name('bias')} {_TIMER_F}",
        f"r{raw} {raw} 0 {number(leak_s / _TIMER_F)}",
        f"s{raw} {raw} 0 {reset_when} {scope.name('reset')}",
        f"e{scaled} {scaled} 0 {raw} 0 {_PERCENT}",
    ]


def _guard_gain(p: dict) -> float:
    return _GUARD_V / p["peak_limit"]


def _current_sense(scope: Scope, p: dict) -> list[str]:
    """`sensed` is the inductor current and `margin` how far it is below the turn-off level, in guard volts."""
    gain, sensed, margin = _guard_gain(p), scope.name("sensed"), scope.name("margin")
    slope = p["slope_compensation"] * period(p) / _PERCENT
    level = (f"{number(p['current_gain'])}*{scope.state('cmp')}"
             f"-{number(slope)}*min({scope.state('on')},{_PERCENT})")
    if late := p.get("slope_after_period"):
        level += f"-{number(slope * late)}*max({scope.state('on')}-{_PERCENT},0)"
    if recovers(p):
        level += f"+{number(slope)}*{scope.state('returned')}"
    floored = f"max({level},{number(p['minimum_peak'])})"
    # A jump of the margin towards its guard would stall the solver, so forced PWM takes the floor away gradually.
    level = f"({floored}+{forced_share(scope)}*({level}-{floored}))" if p["forced_pwm"] else floored
    return [
        f"h{sensed} {sensed} 0 vinductorz{scope.index} {number(gain)}",
        f"b{margin} {margin} 0 v={number(gain)}*({level})-{scope.state('sensed')}",
        *scope.guard("margin", margin, 0.0),
        *scope.guard("sensedvalley", sensed, gain * p["valley_limit"]),
        *scope.guard("sensedzero", sensed, gain * p["zero_cross"]),
    ]


def _returned_ramp(scope: Scope, pins: Pins, p: dict, output: str | None) -> list[str]:
    """`returned`, the ramp that the last pulses had used up, averaged over slope_recovery of them, in percent of a period.

    Two capacitors hand the average on from pulse to pulse. `returned` takes the newest pulse in while it lasts, and `before`
    copies it while the high side is off. Each step is that small share of an on-time, and so is all that can ring after it.
    """
    returned, before, high = (scope.state(label) for label in ("returned", "before", "high"))
    newest = f"{before}+(min({scope.state('on')},{_PERCENT})-{before})*{number(-math.expm1(-1 / p['slope_recovery']))}"
    start = f"{_PERCENT}*{returned_at_start(scope, pins, output)}"
    return [*_follower(scope, "returned", f"{high}>0.5", newest, start), *_follower(scope, "before", f"{high}<0.5", returned, start)]


def _follower(scope: Scope, label: str, condition: str, target: str, start: str) -> list[str]:
    """A level that follows its target within nanoseconds under a condition and otherwise stays."""
    node, level = scope.name(label), scope.state(label)
    return [f"c{node} {node} {scope.name('base')} 1p",
            f"b{node} 0 {node} i=time>0 ? ({condition} ? 1m*({target}-{level}) : 0) : 1m*({start}-{level})",
            f"r{node} {node} 0 1e15"]


def _sequencer(scope: Scope, pins: Pins, p: dict) -> list[str]:
    """Four latches: a pulse is requested, it has begun, the high side carries it, the low side has reached zero current."""
    clock, on, lead, top, off, high = (scope.state(label) for label in ("clock", "on", "lead", "top", "off", "high"))
    margin, sensed = scope.state("margin"), scope.state("sensed")
    # The clock rests at zero for up to three edge times, so the two timers agree only this closely.
    since_clock = f"{clock}+{_after(4 * _clock_edge(p), p)}"
    finished = (f"({margin}<0 && {top}>{_after(p['minimum_on'], p)}) || {top}>{_after(p['maximum_on'], p)}"
                f" || {scope.state('run')}<0.5")
    ready = (f"{scope.state('request')}>0.5 && {scope.state('run')}>0.5"
             f" && {off}>{_after(p['minimum_off'] - rise_delay(p), p)}"
             f" && {sensed}<{number(_guard_gain(p) * p['valley_limit'])}")
    # Forced PWM keeps its frequency also when the command is negative, and then ends each pulse after the minimum on-time.
    ready += f" && ({margin}>0 || {forced(scope)})" if p["forced_pwm"] else f" && {margin}>0"
    return [
        *scope.latch("request", high=f"{high}>0.5 && {on}<={since_clock}",
                     low=f"{high}>0.5 ? {on}>{since_clock} : {clock}<0.02"),
        *scope.latch("high", high=finished, low=f"{ready} && ({_output_demand(scope, pins, p)})"),
        *scope.latch("risen", high=f"{high}<0.5",
                     low=(f"{high}>0.5 && {lead}>{_after(rise_delay(p), p, _lead_leak(p))}"
                          f" && {off}>{_after(p['minimum_off'], p)}")),
        # Blanked at the edge, where unconverged solver iterates of the current pass through zero.
        *scope.latch("idle", high=f"{high}>0.5",
                     low=f"{high}<0.5 && {off}>{_after(_SENSE_BLANKING_S + p['dead_time'], p)}"
                         f" && {sensed}<{_zero_current(scope, p)}"),
    ]


def _current_limit(scope: Scope, p: dict) -> list[str]:
    """The amplifier asks for the peak limit, and the current ended the last pulse. In dropout the maximum on-time does."""
    if not p["short_circuit_voltage"]:
        return []
    limited, top = scope.name("limited"), scope.state("top")
    by_current = f"{scope.state('high')}>0.5 && {scope.state('margin')}<0 && {top}>{_after(p['minimum_on'], p)}"
    return [
        *scope.latch("reached", high=f"{top}>{_after(_STRETCHED * p['maximum_on'], p)}", low=by_current),
        f"b{limited} {limited} 0 v={scope.state('reached')}>0.5 ? {limit_demand(scope, p)} : 0",
    ]


def _output_demand(scope: Scope, pins: Pins, p: dict) -> str:
    """At light load a pulse waits until feedback has fallen to a level that rises with the time since the last one.

    The regulated voltage then rises by light_load_rise as the pulse frequency falls to zero.
    """
    feedback, reference = scope.volts(pins.feedback), number(p["reference"])
    since_last = f"max(({scope.state('held')}+{scope.state('off')})/{_PERCENT},1)"
    skipping = (f"{feedback}<{reference}*({scope.state('ss')}+{number(p['light_load_rise'])}"
                f"*(1-1/{since_last}))")
    commanded = f"{number(p['current_gain'])}*{scope.state('cmp')}>{number(0.95 * p['minimum_peak'])}"
    demand = f"{commanded} || {skipping}"
    return f"{forced(scope)} || {demand}" if p["forced_pwm"] else demand


def _zero_current(scope: Scope, p: dict) -> str:
    threshold = number(_guard_gain(p) * p["zero_cross"])
    if not p["forced_pwm"]:
        return threshold
    return f"({forced(scope)} ? {number(_guard_gain(p) * reverse_limit(p))} : {threshold})"


def _power_stage(scope: Scope, pins: Pins, p: dict) -> list[str]:
    supply, node = scope.name("in"), scope.name("sw")
    off, high, idle = (scope.state(label) for label in ("off", "high", "idle"))
    upper, lower, body = scope.name("upper"), scope.name("lower"), scope.name("body")
    # Forward drop at the valley-limit current; ngspice adds the junction temperature dependence.
    saturation = f"{number(p['valley_limit'])}*exp(-{number(p['diode_voltage'] / _THERMAL_V)})"
    return [
        f"vinputz{scope.index} {pins.vin} {supply} 0",
        f"b{upper} {upper} 0 v=({high}>0.5 && {scope.state('risen')}>0.5) ? 1 : 0",
        # A stopped converter turns both switches off, and the body diode carries the rest of the current.
        (f"b{lower} {lower} 0 v=({high}<0.5 && {idle}<0.5 && {scope.state('run')}>0.5"
         f" && {off}>{_after(p['dead_time'], p)}) ? 1 : 0"),
        f"s{upper} {supply} {node} {upper} 0 {upper}",
        f"s{lower} {node} {scope.ground} {lower} 0 {lower}",
        f".model {upper} sw(ron={number(p['high_resistance'])} roff={_OPEN_OHM} vt=0.5 vh=0)",
        f".model {lower} sw(ron={number(p['low_resistance'])} roff={_OPEN_OHM} vt=0.5 vh=0)",
        *_commutation(scope, p),
        # Both switches are open while the operating point is solved. Nothing else would hold the pin between their diodes.
        f"b{node}rest {node} {scope.ground} i=time>0 ? 0 : {_REST_S}*{scope.power('sw')}",
        f"d{upper} {node} {supply} {body}",
        f"d{lower} {scope.ground} {node} {body}",
        f".model {body} d(is={{{saturation}}} n=1)",
        f"vinductorz{scope.index} {node} {pins.switch} 0",
        f"b{supply} {supply} {scope.ground} i={_overhead(scope, p)}",
    ]


def _commutation(scope: Scope, p: dict) -> list[str]:
    """The inductor current moves between the diode and the high side within the overlap time.

    The high side carries it at the full input voltage meanwhile, which is the overlap loss, and
    the input current has a finite slope behind the inductance of its wiring.
    """
    off, high = scope.state("off"), scope.state("high")
    # The high side closes when both times have passed, and the current has moved by then.
    passed = (f"min({_ramp(scope.state('lead'), p['dead_time'], rise_delay(p), p, _lead_leak(p))}"
              f",{_ramp(off, p['minimum_off'] - p['overlap_time'], p['minimum_off'], p)})")
    rising = f"({scope.state('risen')}>0.5 ? 0 : {passed})"
    falling = f"(1-{_ramp(off, 0, p['overlap_time'], p)})"
    edge = scope.name("edge")
    return [f"b{edge} {scope.name('in')} {scope.name('sw')} i=max({scope.current('inductor')},0)*({high}>0.5 ? {rising} : {falling})"]


def _ramp(timer: str, start: float, end: float, p: dict, leak_s: float = _TIMER_LEAK_S) -> str:
    """Rises from 0 to 1 while a timer runs from one time to the other."""
    low, high = _reading(start, p, leak_s), _reading(end, p, leak_s)
    return f"min(max(({timer}-{number(low)})/{number(high - low)},0),1)"


def _overhead(scope: Scope, p: dict) -> str:
    """Input current beside conduction: bias, and the charge of a pulse as a triangle over the minimum on-time."""
    voltage, elapsed = scope.power("in"), f"{scope.state('on')}/{_after(p['minimum_on'], p)}"
    charge = f"({number(p['switch_capacitance'])}*{voltage}+{number(p['gate_charge'])})"
    pulse = (f"({scope.state('high')}>0.5 ? {charge}/{number(p['minimum_on'])}"
             f"*max(2-abs(4*{elapsed}-2),0) : 0)")
    bias = f"{number(p['shutdown'])}+{scope.state('run')}*{number(p['quiescent'] - p['shutdown'])}"
    return f"min(max({voltage},0),1)*({bias}+{pulse})"
