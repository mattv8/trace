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

from ..connectivity import Element
from .buck_controller import DEFAULTS as CONTROLLER
from .buck_controller import Pins, Scope, controller_lines, number, period, validate

TERMINALS = ("vin", "gnd", "en", "fb", "sw")
CURRENTS = ("input", "inductor")
FAULTS = ()
DEFAULTS = CONTROLLER | {"initial_load": 0.0}
LIMITATIONS = [
    "Behavioral switching approximation, not a manufacturer model or a measurement.",
    "The defaults describe no product. Declare the values of the actual converter and state their source.",
    ("For short windows: a run needs roughly 150 samples per switching period, so 100 000 recorded "
     "samples cover about 650 periods. Use the averaged form for longer transients."),
    ("Between pulses at light load the default trapezoidal integration can show the switch pin alternating around the "
     "output voltage while no current flows. Current and output are unaffected; gear integration avoids it."),
    ("The high side takes over the inductor current linearly within the overlap time, which sets the current slope "
     "behind an input capacitor's inductance. Switch-node ringing, package inductance, gate drive, EMI, thermal "
     "shutdown and self-heating are not modeled. Output-charge and gate losses are drawn from the input as charge."),
    "The model does not check voltage, current or temperature ratings.",
]
VERSIONS = {
    "1": {
        "digest": "3c80632ab56c7bafc6c840cc4fdfc5a18841e7992965b3b866d9e5df3f059cef",
        "characterization": {"part": None, "facts": {}, "assumptions": {}},
        "effects": ["tran"],
    },
}
_PERCENT = 100.0
_CLOCK_EDGE_S = 5e-9
# Below ngspice's charge tolerance, so its truncation control does not refuse a timer reset.
_TIMER_F = 1.5e-16
_TIMER_LEAK_OHM = 5e12
# A reset near 1 ns is fast for the converter and slow enough not to ring with trapezoidal steps.
_TIMER_RESET_OHM = 6e6
_SENSE_BLANKING_S = 5e-9
_OPEN_OHM = 1e8
_GUARD_V = 200.0  # Volts per peak-limit current: 50 mV, the solver's margin, is 1/4000 of the limit.
_THERMAL_V = 0.025865


def emit(part: Element, index: int, fault: str | None) -> list[str]:
    if fault is not None:
        raise ValueError("unsupported converter fault")
    validate(part.parameters)
    return switching_lines(index, Pins(*part.nodes), DEFAULTS | part.parameters)


def switching_lines(index: int, pins: Pins, p: dict) -> list[str]:
    scope = Scope(index, pins.ground)
    return [
        *controller_lines(scope, pins, p),
        *_initial_state(scope, p),
        *_timing(scope, p),
        *_current_sense(scope, p),
        *_sequencer(scope, pins, p),
        *_power_stage(scope, pins, p),
    ]


def _initial_state(scope: Scope, p: dict) -> list[str]:
    """Start discharged and soft-start, or near regulation when a steady load is declared."""
    load = p["initial_load"]
    command = (load + p["minimum_peak"]) / p["current_gain"] if load else 0.0
    states = {"ss": float(load > 0), "cmp": command, "cmpx": command}
    if p["short_circuit_voltage"]:
        states["active"] = 1.1 * (load > 0)
    return [".ic " + " ".join(f"v({scope.name(label)})={number(value)}" for label, value in states.items())]


def _share(duration: float, p: dict) -> str:
    """A duration as percent of the switching period, the unit of the timer nodes."""
    return number(_PERCENT * duration / period(p))


def _rise_delay(p: dict) -> float:
    """From the request of a pulse until the switch node rises: dead time, then the current commutates."""
    return p["dead_time"] + p["overlap_time"]


def _clock_edge(p: dict) -> float:
    return min(_CLOCK_EDGE_S, period(p) / 100)


def _timing(scope: Scope, p: dict) -> list[str]:
    """The clock phase and the time since the high side turned on or off, in percent of a period."""
    clock, high, one = scope.name("clock"), scope.name("high"), scope.name("one")
    cycle, edge = period(p), _clock_edge(p)
    return [
        # The falling edge requests a pulse. It lies inside the period because ngspice can miss a
        # breakpoint that coincides with the period boundary. The negative delay starts mid-ramp,
        # so no pulse is requested while the operating point is being solved.
        (f"v{clock} {clock} {scope.ground} pulse(0 100 {number(-0.75 * cycle)} {number(cycle - 3 * edge)}"
        f" {number(edge)} {number(edge)} {number(cycle)})"),
        f".model {scope.name('reset')} sw(ron={_TIMER_RESET_OHM} roff=1e18 vt=0.5 vh=0)",
        *_timer(scope, "on", f"{one} {high}", p),
        *_timer(scope, "off", f"{high} {scope.ground}", p),
        *_guard(scope, "on", _share(_rise_delay(p), p), suffix="rise"),
        *_guard(scope, "on", _share(_rise_delay(p) + p["minimum_on"], p)),
        *_guard(scope, "on", _share(_rise_delay(p) + p["maximum_on"], p), suffix="max"),
        *_guard(scope, "off", _share(p["minimum_off"] - p["dead_time"], p)),
        f"s{scope.name('held')} {scope.name('on')} {scope.name('held')} {high} {scope.ground} {scope.name('follow')}",
        f".model {scope.name('follow')} sw(ron=1 roff=1e18 vt=0.5 vh=0)",
        f"c{scope.name('held')} {scope.name('held')} {scope.ground} {_TIMER_F}",
        f"r{scope.name('held')} {scope.name('held')} {scope.ground} {_TIMER_LEAK_OHM}",
    ]


def _timer(scope: Scope, label: str, reset_when: str, p: dict) -> list[str]:
    raw, scaled = scope.name(f"{label}raw"), scope.name(label)
    return [
        f"i{raw} {scope.ground} {raw} {number(_TIMER_F / period(p))}",
        f"c{raw} {raw} {scope.ground} {_TIMER_F}",
        f"r{raw} {raw} {scope.ground} {_TIMER_LEAK_OHM}",
        f"s{raw} {raw} {scope.ground} {reset_when} {scope.name('reset')}",
        f"e{scaled} {scaled} {scope.ground} {raw} {scope.ground} {_PERCENT}",
    ]


def _guard(scope: Scope, label: str, threshold: str, suffix: str = "") -> list[str]:
    """An unconnected switch that makes the solver step finely where a node crosses a threshold."""
    guard = scope.name(f"g{label}{suffix}")
    return [
        f"s{guard} {scope.ground} {scope.ground} {scope.name(label)} {scope.ground} {guard}",
        f".model {guard} sw(ron=1e12 roff=1e12 vt={threshold} vh=0)",
    ]


def _guard_gain(p: dict) -> float:
    return _GUARD_V / p["peak_limit"]


def _current_sense(scope: Scope, p: dict) -> list[str]:
    """`sensed` is the inductor current and `margin` how far it is below the turn-off level, in guard volts."""
    gain, sensed, margin = _guard_gain(p), scope.name("sensed"), scope.name("margin")
    slope = p["slope_compensation"] * period(p) / _PERCENT
    level = (f"{number(p['current_gain'])}*{scope.state('cmp')}"
             f"-{number(slope)}*min({scope.state('on')},{_PERCENT})")
    if not p["forced_pwm"]:
        level = f"max({level},{number(p['minimum_peak'])})"
    return [
        f"h{sensed} {sensed} {scope.ground} vinductorz{scope.index} {number(gain)}",
        f"b{margin} {margin} {scope.ground} v={number(gain)}*({level})-{scope.volts(sensed)}",
        *_guard(scope, "margin", "0"),
        *_guard(scope, "sensed", number(gain * p["valley_limit"]), suffix="valley"),
        *_guard(scope, "sensed", number(gain * p["zero_cross"]), suffix="zero"),
    ]


def _sequencer(scope: Scope, pins: Pins, p: dict) -> list[str]:
    """Three latches: a pulse is requested, the high side is on, the low side has reached zero current."""
    clock, on, off, high = (scope.state(label) for label in ("clock", "on", "off", "high"))
    margin, sensed = scope.state("margin"), scope.state("sensed")
    # The clock rests at zero for up to three edge times, so the two timers agree only this closely.
    since_clock = f"{clock}+{_share(4 * _clock_edge(p), p)}"
    finished = (f"({margin}<0 && {on}>{_share(_rise_delay(p) + p['minimum_on'], p)})"
                f" || {on}>{_share(_rise_delay(p) + p['maximum_on'], p)} || {scope.state('run')}<0.5")
    ready = (f"{scope.state('request')}>0.5 && {scope.state('run')}>0.5"
             f" && {off}>{_share(p['minimum_off'] - p['dead_time'], p)}"
             f" && {sensed}<{number(_guard_gain(p) * p['valley_limit'])} && {margin}>0")
    return [
        *scope.latch("request", high=f"{high}>0.5 && {on}<={since_clock}",
                     low=f"{high}>0.5 ? {on}>{since_clock} : {clock}<0.02"),
        *scope.latch("high", high=finished, low=f"{ready} && ({_output_demand(scope, pins, p)})"),
        # Blanked at the edge, where unconverged solver iterates of the current pass through zero.
        *scope.latch("idle", high=f"{high}>0.5",
                     low=f"{high}<0.5 && {off}>{_share(_SENSE_BLANKING_S + p['dead_time'], p)}"
                         f" && {sensed}<{_zero_current(scope, p)}"),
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
    if p["forced_pwm"]:
        # A charged output is not discharged: skipping stays active until soft start has finished.
        return f"{scope.state('ss')}>0.99 || {skipping}"
    return f"{commanded} || {skipping}"


def _zero_current(scope: Scope, p: dict) -> str:
    threshold = number(_guard_gain(p) * p["zero_cross"])
    if not p["forced_pwm"]:
        return threshold
    return f"({scope.state('ss')}>0.99 ? {number(-0.5 * _GUARD_V)} : {threshold})"


def _power_stage(scope: Scope, pins: Pins, p: dict) -> list[str]:
    supply, node = scope.name("in"), scope.name("sw")
    on, off, high, idle = (scope.state(label) for label in ("on", "off", "high", "idle"))
    upper, lower, body = scope.name("upper"), scope.name("lower"), scope.name("body")
    # Forward drop at the valley-limit current; ngspice adds the junction temperature dependence.
    saturation = f"{number(p['valley_limit'])}*exp(-{number(p['diode_voltage'] / _THERMAL_V)})"
    return [
        f"vinputz{scope.index} {pins.vin} {supply} 0",
        f"b{upper} {upper} {scope.ground} v=({high}>0.5 && {on}>{_share(_rise_delay(p), p)}) ? 1 : 0",
        (f"b{lower} {lower} {scope.ground}"
         f" v=({high}<0.5 && {idle}<0.5 && {off}>{_share(p['dead_time'], p)}) ? 1 : 0"),
        f"s{upper} {supply} {node} {upper} {scope.ground} {upper}",
        f"s{lower} {node} {scope.ground} {lower} {scope.ground} {lower}",
        f".model {upper} sw(ron={number(p['high_resistance'])} roff={_OPEN_OHM} vt=0.5 vh=0)",
        f".model {lower} sw(ron={number(p['low_resistance'])} roff={_OPEN_OHM} vt=0.5 vh=0)",
        *_commutation(scope, p),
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
    on, off, high = (scope.state(label) for label in ("on", "off", "high"))
    dead, overlap = _share(p["dead_time"], p), _share(p["overlap_time"], p)
    rising = f"min(max(({on}-{dead})/{overlap},0),1)*({on}<={_share(_rise_delay(p), p)} ? 1 : 0)"
    falling = f"max(1-{off}/{overlap},0)"
    edge = scope.name("edge")
    return [f"b{edge} {scope.name('in')} {scope.name('sw')} i=max({scope.current('inductor')},0)*({high}>0.5 ? {rising} : {falling})"]


def _overhead(scope: Scope, p: dict) -> str:
    """Input current beside conduction: bias, and the charge of a pulse as a triangle over the minimum on-time."""
    voltage, elapsed = scope.state("in"), f"{scope.state('on')}/{_share(p['minimum_on'], p)}"
    charge = f"({number(p['switch_capacitance'])}*{voltage}+{number(p['gate_charge'])})"
    pulse = (f"({scope.state('high')}>0.5 ? {charge}/{number(p['minimum_on'])}"
             f"*max(2-abs(4*{elapsed}-2),0) : 0)")
    bias = f"{number(p['shutdown'])}+{scope.state('run')}*{number(p['quiescent'] - p['shutdown'])}"
    return f"min(max({voltage},0),1)*({bias}+{pulse})"
