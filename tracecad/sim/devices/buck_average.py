"""Averaged synchronous step-down converter with peak current control.

The switch node carries the period average of the switching form. The inner current loop is a
controlled current source: for a peak level, a slope and the average switch voltage, the average
inductor current follows from the triangle geometry. A small capacitance at the switch node
resonates with the external inductor at half the switching frequency, which reproduces the
sampling behavior of the current loop (V. Vorperian, "Analysis of current-mode controlled PWM
converters using the model of the current controlled PWM switch", PCIM 1990). The same expressions
serve continuous and discontinuous conduction, pulse skipping, dropout and current limit, and
their linearisation gives the loop response in an AC analysis.
"""

import math
from itertools import pairwise

from ..connectivity import Element
from .buck_controller import (
    DEFAULTS,
    IDLE_COMMAND,
    Pins,
    Scope,
    controller_lines,
    highest_command,
    maximum_duty,
    number,
    period,
    validate,
)

TERMINALS = ("vin", "gnd", "en", "fb", "sw")
CURRENTS = ("input", "inductor")
FAULTS = ()
LIMITATIONS = [
    "Behavioral averaged approximation, not a manufacturer model or a measurement.",
    "The defaults describe no product. Declare the values of the actual converter and state their source.",
    ("Averages over the switching period: no ripple. The loop response matches the switching form up to a fifth of the "
     "switching frequency. Use the switching form for ripple, peak current and pulse patterns."),
    ("While pulses are skipped at light load the output is the valley of the real ripple, and an AC response is not a "
     "statement about stability: the regulator then works pulse by pulse."),
    ("The current loop needs the inductance at the switch pin. It is read from the only inductor there; "
     "otherwise the converter is refused. A declared saturation curve is followed at the average current."),
    ("Pulses that would be shorter than the minimum on-time, output ripple fed back through a "
     "feed-forward capacitor, layout inductance, thermal shutdown and self-heating are not modeled."),
    ("An operating point with a constant-current load above the current limit may not converge. "
     "Start with a smaller load and step or ramp it."),
    "The model does not check voltage, current or temperature ratings.",
]
VERSIONS = {
    "1": {
        "digest": "c2a930d756ca3b6d12f0a322e113c63ef4184707809cc25c2fe4ba9b7806f945",
        "characterization": {"part": None, "facts": {}, "assumptions": {}},
        "effects": ["op", "tran", "ac"],
    },
}
_SMALLEST_DUTY = 1e-3
_FINE_SHARE = 1e-3
_AID_STIFFNESS, _AID_KNEE = 10.0, 1e-3
_RUN_FILTER_OHM, _RUN_FILTER_F = 1e3, 1e-9
# As a share of the impedance of the sampling resonance; 2 is critical damping.
_CONTINUOUS_DAMPING, _INTERRUPTED_DAMPING = 0.01, 2.0
_FLOOR_MARGIN = 0.1  # The peak counts as commanded once it exceeds the minimum by this share.


def context(part: Element, parts: list[Element], corner: dict) -> dict:
    return {"inductor": switch_inductor(part.nodes[TERMINALS.index("sw")], parts, corner)}


def switch_inductor(switch: str, parts: list[Element], corner: dict) -> Element | None:
    """The only working inductor at the switch node, or None when it is ambiguous."""
    attached = [part for part in parts
                if part.kind == "inductor" and part.ref not in corner.get("faults", {})
                and switch in part.nodes and len(set(part.nodes)) == 2]
    return attached[0] if len(attached) == 1 else None


def emit(part: Element, index: int, fault: str | None, *, inductor: Element | None = None) -> list[str]:
    if fault is not None:
        raise ValueError("unsupported converter fault")
    validate(part.parameters)
    require_inductor(part, inductor)
    return average_lines(index, Pins(*part.nodes), DEFAULTS | part.parameters, inductor)


def require_inductor(part: Element, inductor: Element | None) -> None:
    if inductor is None:
        raise ValueError(f"INDUCTOR: {part.ref}: the averaged converter needs exactly one inductor at its switch pin")


def average_lines(index: int, pins: Pins, p: dict, inductor: Element) -> list[str]:
    scope = Scope(index, pins.ground)
    return [
        *controller_lines(scope, pins, p),
        *_command_aid(scope, pins, p),
        *_running(scope),
        *_conduction(scope, p, inductor),
        *_activity(scope, pins, p),
        *_switch_node(scope, pins, p, inductor.parameters["value"]),
        *_input(scope, pins, p),
    ]


def _smaller(first: str, second: str, width: float) -> str:
    """A minimum with a rounded corner; the solver chatters on hard ones."""
    return f"(0.5*(({first})+({second})-sqrt((({first})-({second}))^2+{number(width**2)})))"


def _larger(first: str, second: str, width: float) -> str:
    return f"(0.5*(({first})+({second})+sqrt((({first})-({second}))^2+{number(width**2)})))"


def _define(scope: Scope, label: str, expression: str) -> str:
    node = scope.name(label)
    return f"b{node} {node} {scope.ground} v={expression}"


def _running(scope: Scope) -> list[str]:
    """Round the start and stop edges so they do not restart the integration of the whole board."""
    source, buffered, node = scope.name("run"), scope.name("runx"), scope.name("running")
    return [
        f"e{buffered} {buffered} {scope.ground} {source} {scope.ground} 1",
        f"r{node} {buffered} {node} {_RUN_FILTER_OHM}",
        f"c{node} {node} {scope.ground} {_RUN_FILTER_F}",
    ]


def _freewheel_drop(p: dict) -> float:
    """Average extra drop while the body diode conducts in the two dead times."""
    return 2 * p["dead_time"] / period(p) * p["diode_voltage"]


def _inductance(inductor: Element, current: str) -> str:
    """Inductance at the present current, from the declared saturation curve if there is one."""
    nominal, curve = inductor.parameters["value"], inductor.manifest.get("bias_curve")
    if curve is None:
        return number(nominal)
    changes = [f"({number((high - low) / (right - left))})*min(max(abs({current})-{number(left)},0),{number(right - left)})"
               for (left, low), (right, high) in pairwise(curve)]
    return f"({number(nominal)}*({number(curve[0][1])}+{'+'.join(changes)}))"


def _conduction(scope: Scope, p: dict, inductor: Element) -> list[str]:
    """Triangle geometry of one pulse, with times as a share of the period and levels in amperes.

    `duty` balances the inductor in steady continuous conduction and `rise` is the current ramp of
    a full period. The commanded on-time `pulse` is shorter than `duty` when the current starts
    from zero and longer when the period stretches until the current has fallen to the valley
    limit. `peak` is the level at which the pulse ends, `centre` the middle of the triangle.
    """
    current, node = scope.current("inductor"), scope.state("swx")
    supply, cycle = scope.state("in"), period(p)
    drop, high, low = number(_freewheel_drop(p)), number(p["high_resistance"]), number(p["low_resistance"])
    slope, fine = number(p["slope_compensation"] * cycle), 1e-3 * p["peak_limit"]
    command = f"{number(p['current_gain'])}*min({scope.state('cmp')},{number(highest_command(p))})"
    duty, rise, pulse = (scope.state(label) for label in ("duty", "rise", "pulse"))
    span = f"max({supply}-{current}*{number(p['high_resistance'] - p['low_resistance'])}+{drop},0.5)"
    from_valley = _larger(duty, f"({command}-{number(p['valley_limit'])})/({slope}+{rise})", _FINE_SHARE)
    level = f"{command}-{slope}*min({pulse},1)"
    if p["forced_pwm"]:
        timing = [_define(scope, "pulse", from_valley), _define(scope, "peak", level)]
    else:
        floor = number(p["minimum_peak"])
        from_zero = f"max({command}/({slope}+{rise}),{floor}/{rise})"
        timing = [_define(scope, "pulse", _smaller(from_zero, from_valley, _FINE_SHARE)),
                  _define(scope, "peak", _larger(level, floor, fine))]
    return [
        _define(scope, "duty", f"min(max(({node}+{current}*{low}+{drop})/{span},{_SMALLEST_DUTY}),1)"),
        _define(scope, "rise", f"{number(cycle)}*max({supply}-{current}*{high}-{node},1m)/{_inductance(inductor, current)}"),
        *timing,
        _define(scope, "centre", f"{scope.state('peak')}-0.5*{rise}*{pulse}"),
    ]


def _activity(scope: Scope, pins: Pins, p: dict) -> list[str]:
    """Share of the clock pulses used: falls from 1 to 0 as feedback rises by light_load_rise at an idle command."""
    if p["forced_pwm"]:
        return [_define(scope, "activity", "1")]
    reference = number(p["reference"])
    excess = (f"({scope.volts(pins.feedback)}-{reference}*{scope.state('ss')})"
              f"/{number(p['reference'] * p['light_load_rise'])}")
    peak = p["minimum_peak"]
    command = f"{number(p['current_gain'])}*{scope.state('cmp')}"
    idle = f"min(max(({number(peak)}-{command})/{number((1 - IDLE_COMMAND) * peak * 0.8)},0),1)"
    return [_define(scope, "activity", f"1-min(max({excess},0),1)*{idle}")]


def _switch_node(scope: Scope, pins: Pins, p: dict, inductance: float) -> list[str]:
    """The average current fed to the switch pin, bounded by what the two switches can carry.

    The high side cannot lift the pin above the input less its drop, and while running the low
    side holds it near ground against the inductor current.
    """
    node, averaged, supply = scope.name("sw"), scope.name("swx"), scope.name("in")
    duty, pulse, centre, flow = (scope.state(label) for label in ("duty", "pulse", "centre", "flow"))
    share, fine = maximum_duty(p), 1e-3 * p["peak_limit"]
    resistance = share * p["high_resistance"] + (1 - share) * p["low_resistance"]
    highest = (f"({number(share)}*{scope.volts(supply)}-{number((1 - share) * _freewheel_drop(p))}"
               f"-{scope.volts(node)})/{number(resistance)}")
    lowest = f"-{scope.volts(node)}/{number(p['low_resistance'])}"
    sampling = period(p)**2 / (math.pi**2 * inductance)
    return [
        _define(scope, "flow", f"{centre}*{_smaller(f'{pulse}/{duty}', '1', _FINE_SHARE)}"),
        (f"b{node} {scope.ground} {node} i=max({scope.state('running')},0)*({scope.state('activity')}"
        f"*{_larger(_smaller(flow, highest, fine), lowest, fine)}-{_operating_point_aid(scope, pins, p)})"),
        *_damping(scope, p, math.sqrt(inductance / sampling)),
        f"c{averaged} {averaged} {scope.ground} {number(sampling)}",
        f"r{node} {node} {scope.ground} 1e8",
        *_diode(scope.name("low"), scope.ground, node, p),
        *_diode(scope.name("high"), node, supply, p),
        f"vinductorz{scope.index} {node} {pins.switch} 0",
    ]


def _damping(scope: Scope, p: dict, impedance: float) -> list[str]:
    """Resistance between the switch node and the sampling capacitance.

    The sampling resonance belongs to continuous conduction at the fixed frequency. A pulse that
    starts from zero current remembers nothing of the previous one, so the resonance is damped
    when pulses are skipped, shortened, stretched or held at the minimum peak, and while the
    converter is off.
    """
    node, averaged = scope.name("sw"), scope.name("swx")
    duty, pulse = scope.state("duty"), scope.state("pulse")
    sampled = f"{scope.state('running')}*{scope.state('activity')}*min({pulse}/{duty},{duty}/{pulse})"
    if not p["forced_pwm"]:
        sampled += f"*min({number(1 / _FLOOR_MARGIN)}*({scope.state('peak')}/{number(p['minimum_peak'])}-1),1)"
    resistance = f"{number(impedance)}*({_CONTINUOUS_DAMPING}+{_INTERRUPTED_DAMPING}*(1-{sampled}))"
    return _small_current(averaged, node, averaged, f"v({node},{averaged})/({resistance})", p)


def _small_current(name: str, start: str, end: str, current: str, p: dict) -> list[str]:
    """A current that is often tiny beside the inductor current.

    The solver tests a controlled source against its own size, so solver noise from the large
    currents would never pass for a tiny one. The offset, which the second source cancels, makes
    the tolerance refer to the large currents.
    """
    offset = number(p["valley_limit"])
    return [f"b{name} {start} {end} i={offset}+{current}", f"i{name} {end} {start} {offset}"]


def _operating_point_aid(scope: Scope, pins: Pins, p: dict) -> str:
    """Extra current drawn from the switch node, only while the operating point is solved.

    Far from regulation the converter is a current source, so with a constant-current load nothing
    leads Newton's method back to the regulated voltage. This adds a conductance towards it. It
    vanishes together with its slope at every solution, so it changes neither the operating point
    nor an AC analysis: at the amplifier's own balance, in the light-load band, and with the
    command at its limit in dropout or overload.
    """
    reference = p["reference"]
    stiffness = f"{number(_AID_STIFFNESS * p['peak_limit'] / reference)}"
    ceiling = f"{scope.volts(pins.feedback)}-{number(reference)}*({scope.state('ss')}+{number(p['light_load_rise'])})"
    excess, shortfall = _beyond(ceiling, _AID_KNEE * reference), _shortfall(scope, pins, p)
    limited = f"({scope.state('cmp')}<{number(highest_command(p))} ? 1 : 0)"
    return f"(time>0 ? 0 : {stiffness}*({excess}-{limited}*{shortfall}))"


def _command_aid(scope: Scope, pins: Pins, p: dict) -> list[str]:
    """Move the command through the range where slope compensation holds the current at its minimum peak.

    The current does not depend on the command there, which leaves Newton's method without a
    direction. No operating point below regulation lies inside that range.
    """
    if p["forced_pwm"]:
        return []
    node, peak = scope.name("cmp"), p["minimum_peak"]
    slope = number(p["slope_compensation"] * period(p))
    end = f"({number(peak)}+{slope}*min({scope.state('duty')},{number(peak)}/{scope.state('rise')}))/{number(p['current_gain'])}"
    missing = _beyond(f"{end}-{scope.state('cmp')}", 0.02 * peak / p["current_gain"])
    below = f"min({_shortfall(scope, pins, p)}/{number(0.01 * p['reference'])},1)"
    return [f"b{node}x {scope.ground} {node} i=time>0 ? 0 : {number(10 / p['compensation_resistance'])}*{missing}*{below}"]


def _shortfall(scope: Scope, pins: Pins, p: dict) -> str:
    """Feedback voltage missing to the amplifier's balance."""
    offset = f"{scope.state('cmp')}/{number(p['amplifier_gm'] * p['amplifier_resistance'])}"
    balance = f"{number(p['reference'])}*{scope.state('ss')}-{offset}"
    return _beyond(f"{balance}-{scope.volts(pins.feedback)}", _AID_KNEE * p["reference"])


def _beyond(excess: str, knee: float) -> str:
    """The positive part of a quantity, starting with zero slope and linear beyond the knee."""
    positive = f"max({excess},0)"
    return f"({positive}^2/({positive}+{number(knee)}))"


def _diode(name: str, anode: str, cathode: str, p: dict) -> list[str]:
    """A body diode with its declared voltage at the valley limit and a bounded conductance.

    The solver checks the current of an exponential diode against 0.1% of the node voltage, which
    at tens of volts accepts operating points that are wrong by orders of magnitude.
    """
    onset = 0.8 * p["diode_voltage"]
    span = p["diode_voltage"] - onset
    drop = f"(v({anode},{cathode})-{number(onset)})/{number(span)}"
    return _small_current(name, anode, cathode, f"{number(2 * p['valley_limit'])}*{_beyond(drop, 1.0)}", p)


def _input(scope: Scope, pins: Pins, p: dict) -> list[str]:
    """Input current: the high side carries the inductor current for the duty share, plus losses and bias.

    The duty covers the drops of the average current. Pulses with gaps between them have a higher
    rms value and switch at a higher current for the same average.
    """
    supply, voltage, run = scope.name("in"), scope.state("in"), scope.state("running")
    current, centre = scope.current("inductor"), scope.state("centre")
    duty, pulse, rise = (scope.state(label) for label in ("duty", "pulse", "rise"))
    charge = (f"({number(p['switch_capacitance'])}*{voltage}+{number(p['gate_charge'])}"
              f"+{number(p['overlap_time'])}*max({centre},abs({current})))")
    # Fewer edges while pulses are skipped, and while the valley limit stretches the period.
    pulses = f"{run}*{scope.state('activity')}"
    edges = f"{pulses}*min({duty}/{pulse},1)*{number(p['switching_frequency'])}*{charge}"
    resistance = f"({duty}*{number(p['high_resistance'])}+(1-{duty})*{number(p['low_resistance'])})"
    squares = f"{pulses}*min({pulse}/{duty},1)*({centre}^2+({rise}*{pulse})^2/12)"
    heating = f"{resistance}*max({squares}-{current}^2,0)/max({voltage},1)"
    return [
        f"vinputz{scope.index} {pins.vin} {supply} 0",
        (f"b{supply} {supply} {scope.ground} i={run}*{duty}*{current}"
        f"+min(max({voltage},0),1)*({number(p['shutdown'])}+{run}*{number(p['quiescent'] - p['shutdown'])}"
        f"+{edges}+{heating})"),
    ]
