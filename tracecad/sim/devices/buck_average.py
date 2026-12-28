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
    INTERRUPTIONS,
    PEAK_LIMIT,
    Pins,
    Scope,
    controller_lines,
    counts_on_time,
    elapsed,
    forced_share,
    highest_command,
    limit_demand,
    maximum_duty,
    number,
    period,
    pulse_lead,
    recovers,
    returned_at_start,
    reverse_limit,
    rise_delay,
    running_share,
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
    PEAK_LIMIT,
    INTERRUPTIONS,
    "The model does not check voltage, current or temperature ratings.",
]
VERSIONS = {
    "1": {
        "digest": "dbd5cb6c31acc9194d81e651ba69cb942f8828b49416bd02670e3644326a45cd",
        "characterization": {"part": None, "facts": {}, "assumptions": {}},
        "effects": ["op", "tran", "ac"],
    },
}
_SMALLEST_DUTY = 1e-3
_FADED = 0.5  # Of the lock-out threshold.
_LEAST_RAMP_V = 1e-3  # The inductor current rises at least this slowly during a pulse, also in dropout.
_FINE_SHARE = 1e-3
_AID_STIFFNESS, _AID_KNEE = 10.0, 1e-3
_AID_END, _AID_END_FORCED = 1e-6, 1e-2  # As a share of the peak limit, how far the aid reaches beyond the stage.
_ACCEPTED, _ACCEPTED_FORCED = 5e-6, 1e-2  # The same share of a current that breaks a law of the converter.
_CREATED = 1e-4  # As a share of the peak limit at the input voltage, power that comes from nowhere.
_LARGE_ERROR = 0.01  # A regulation error that needs a reason at an operating point.
# As a share of the impedance of the sampling resonance; 2 is critical damping.
_CONTINUOUS_DAMPING, _INTERRUPTED_DAMPING, _REVERSE_DAMPING = 0.01, 2.0, 20.0
_REVERSE_MARGIN = 0.02  # As a share of the peak limit, how much more is asked for once the reverse limit counts.
_LONGEST_REVERSE = 100  # Periods at the reverse limit that the averaged form may show.
_LAG_PERIODS = 0.1  # Short beside a pulse, and long beside the shortest steps of the solver.
_LEAST_RATE = 1e-3  # Of the clock, for an average over pulses at an operating point.
_FLOOR_MARGIN = 0.1  # The peak counts as commanded once it exceeds the minimum by this share.
_VALLEY_MARGIN = 0.1  # The average current counts as below the valley limit when it is lower by this share.
# Shares of the reference: the regulation error that turns a watched phase by one radian, and the range watched.
_WATCHED_ERRORS, _WATCHED_RANGE = (0.02, 0.006), 0.04


def context(part: Element, parts: list[Element], corner: dict) -> dict:
    return surroundings(part, part.nodes[TERMINALS.index("sw")], parts, corner)


def surroundings(converter: Element, switch: str, parts: list[Element], corner: dict) -> dict:
    """What the averaged form needs from its circuit and its bench.

    A declared voltage at the inductor is all that is known of the past. Any other output starts settled.
    """
    inductor = own_inductor(converter, switch, parts, corner)
    held = inductor is not None and not corner.get("held_nodes", frozenset()).isdisjoint(inductor.nodes)
    output = next((node for node in inductor.nodes if node != switch), None) if inductor else None
    declared_output = output if output in corner.get("held_nodes", frozenset()) else None
    return {"inductor": inductor, "output_held": held, "declared_output": declared_output}


def own_inductor(converter: Element, switch: str, parts: list[Element], corner: dict) -> Element | None:
    """The only working inductor at the switch pin, or None when it is ambiguous.

    The current law assumes that this converter alone drives the inductor.
    """
    attached = [part for part in parts
                if part.kind == "inductor" and part.ref not in corner.get("faults", {})
                and switch in part.nodes and len(set(part.nodes)) == 2]
    if len(attached) != 1:
        return None
    inductor = attached[0]
    for other in parts:
        if other.ref != converter.ref and _switch_pin(other) in inductor.nodes:
            raise ValueError(f"INDUCTOR: {converter.ref}: the averaged converter needs {inductor.ref} for itself, "
                             f"but the switch pin of {other.ref} drives it too")
    return inductor


def guards(part: Element, index: int) -> list[dict]:
    """Refuse an operating point that the converter cannot hold, and a run that stays where the average is no answer."""
    checks = [{"quantity": f"v(buckimpossiblez{index})", "limit": 1.0, "message": (
        f"OPERATING_POINT: {part.ref}: the solver found a voltage or current that this converter cannot sustain. "
        "Try a tighter reltol or the switching form")}]
    if part.parameters.get("forced_pwm"):
        checks.append({"quantity": f"v(buckreversedz{index})", "limit": 1.0, "message": (
            f"REVERSE_LIMIT: {part.ref}: forced PWM stays at its reverse current limit for more than {_LONGEST_REVERSE} periods, "
            "because something else holds the output up or it was charged far above its set point. The averaged form does "
            "not follow the pulses there. Use the switching form")})
    return checks


def _switch_pin(part: Element) -> str | None:
    terminals = part.manifest.get("terminals", ())
    return part.nodes[terminals.index("sw")] if "sw" in terminals else None


def emit(part: Element, index: int, fault: str | None, *, inductor: Element | None = None,
         output_held: bool = False, declared_output: str | None = None) -> list[str]:
    if fault is not None:
        raise ValueError("unsupported converter fault")
    validate(part.parameters)
    require_inductor(part, inductor)
    return average_lines(index, Pins(*part.nodes), DEFAULTS | part.parameters, inductor,
                         output_held=output_held, declared_output=declared_output)


def require_inductor(part: Element, inductor: Element | None) -> None:
    if inductor is None:
        raise ValueError(f"INDUCTOR: {part.ref}: the averaged converter needs exactly one inductor at its switch pin")


def average_lines(index: int, pins: Pins, p: dict, inductor: Element, *, output_held: bool,
                  declared_output: str | None = None) -> list[str]:
    scope = Scope(index, pins.ground)
    return [
        *controller_lines(scope, pins, p, starts_cold=output_held),
        *([] if output_held else _command_aid(scope, pins, p)),
        *_conduction(scope, p, inductor),
        *(_returned_ramp(scope, pins, p, output_held, declared_output) if recovers(p) else []),
        *_activity(scope, pins, p, output_held),
        *_switch_node(scope, pins, p, inductor.parameters["value"], output_held),
        *_input(scope, pins, p),
        *_step_control(scope, pins, p),
        *_plausibility(scope, pins, p, output_held),
    ]


def _smaller(first: str, second: str, width: float) -> str:
    """A minimum with a rounded corner; the solver chatters on hard ones."""
    return f"(0.5*(({first})+({second})-sqrt((({first})-({second}))^2+{number(width**2)})))"


def _larger(first: str, second: str, width: float) -> str:
    return f"(0.5*(({first})+({second})+sqrt((({first})-({second}))^2+{number(width**2)})))"


def _define(scope: Scope, label: str, expression: str) -> str:
    node = scope.name(label)
    return f"b{node} {node} 0 v={expression}"


def _once_forced(scope: Scope, p: dict, emulated: str, forced: str) -> str:
    """The first expression with diode emulation, and the second one from where forced PWM begins."""
    return f"(({emulated})+{forced_share(scope)}*(({forced})-({emulated})))" if p["forced_pwm"] else emulated


def _diode_volt_seconds(p: dict) -> float:
    """What the body diode takes from the switch pin per pulse, in both dead times and while the current commutates."""
    return min(p["dead_time"] + rise_delay(p), p["minimum_off"]) * p["diode_voltage"]


def _diode_drop(scope: Scope, p: dict, inductor: Element) -> str:
    """Average of those volt-seconds over the time in which a pulse carries current.

    A pulse that starts from zero has no current to commutate. Instead the diode takes over from the
    low side at the zero-current threshold and carries the rest of the current down to zero.
    """
    duty, rise, pulse, centre = (scope.state(label) for label in ("duty", "rise", "pulse", "centre"))
    commutated = f"min(max(({centre}-0.5*{rise}*{pulse})/{number(p['zero_cross'])},0),1)"
    tail = f"{number(inductor.parameters['value'] * p['zero_cross'])}/(max({scope.power('swx')},0)+{number(p['diode_voltage'])})"
    conducting = f"({number(p['dead_time'])}+{commutated}*{number(rise_delay(p))}+(1-{commutated})*{tail})"
    emulated = f"{number(p['diode_voltage'] / period(p))}*{conducting}*max({duty}/{pulse},1)"
    return _once_forced(scope, p, emulated, f"{_reversible_volt_seconds(scope, p)}*{number(1 / period(p))}")


def _reversible_volt_seconds(scope: Scope, p: dict) -> str:
    """The same volt-seconds when the current may reverse.

    A reversed current flows through the other diode, which holds the pin above the input in the dead time. Either way the
    diode takes power from the inductor. The pulse begins at the valley of the current and ends at its peak.
    """
    current, half = scope.current("inductor"), f"0.5*{scope.state('rise')}*{scope.state('duty')}"
    falls, rises = (f"min(max(({current}{side}{half})/{number(p['zero_cross'])},-1),1)" for side in ("+", "-"))
    times = p["dead_time"] + rise_delay(p)
    weight = _diode_volt_seconds(p) / times
    return f"({number(weight * p['dead_time'])}*{falls}+{number(weight * rise_delay(p))}*{rises})"


def _inductance(scope: Scope, inductor: Element) -> str:
    """Inductance that gives a pulse its distance from peak to average, following a declared saturation curve.

    A falling inductance bends the current ramp. To first order the average current then lies below the
    peak by half of a straight ramp that has the inductance at one sixth of the ripple above the average.
    """
    nominal, curve = inductor.parameters["value"], inductor.manifest.get("bias_curve")
    if curve is None:
        return number(nominal)
    ripple = f"{scope.state('rise')}*{scope.state('pulse')}"
    level = f"(max(abs({scope.current('inductor')}),{ripple}/2)+{ripple}/6)"
    changes = [f"({number((high - low) / (right - left))})*min(max({level}-{number(left)},0),{number(right - left)})"
               for (left, low), (right, high) in pairwise(curve)]
    return f"({number(nominal)}*({number(curve[0][1])}+{'+'.join(changes)}))"


def _conduction(scope: Scope, p: dict, inductor: Element) -> list[str]:
    """Triangle geometry of one pulse, with times as a share of the period and levels in amperes.

    `duty` balances the inductor in steady continuous conduction and `rise` is the current ramp of
    a full period. In dropout the off-time stays at its minimum and the period stretches, so the
    diode conducts less often. The commanded on-time `pulse` is shorter than `duty` when the current starts
    from zero and longer when the period stretches until the current has fallen to the valley
    limit. `peak` is the level at which the pulse ends, `centre` the middle of the triangle.
    With slope_recovery the command gets back `returned`, see `_returned_ramp`.
    """
    current, node = scope.current("inductor"), scope.power("swx")
    supply, cycle = _pulse_supply(scope, p), period(p)
    high, low = number(p["high_resistance"]), number(p["low_resistance"])
    diode, stretched = _diode_drop(scope, p, inductor), number(_diode_volt_seconds(p) / p["minimum_off"])
    if p["forced_pwm"]:
        # A reversed current turns the sign of the drop. Without the maximum, the smaller duty cycle in `volt_seconds`
        # would then be that of dropout everywhere.
        reversible = f"max({_reversible_volt_seconds(scope, p)}*{number(1 / p['minimum_off'])},{scope.state('drop')})"
        stretched = _once_forced(scope, p, stretched, reversible)
    slope, fine = number(p["slope_compensation"] * cycle), 1e-3 * p["peak_limit"]
    highest = f"{number(p['current_gain'])}*min({scope.state('cmp')},{number(highest_command(p))})"
    if recovers(p):
        highest = f"({highest}+{slope}*{scope.state('returned')})"
    # What is left of the command when the current begins to rise.
    command = f"({highest}-{number(p['slope_compensation'] * rise_delay(p))})"
    duty, rise, pulse = (scope.state(label) for label in ("duty", "rise", "pulse"))
    freewheeling = f"{node}+{current}*{low}"
    span = f"max({supply}-{current}*{number(p['high_resistance'] - p['low_resistance'])},0.5)"
    drop, off_drop = scope.state("drop"), scope.state("offdrop")
    volt_seconds = f"min(({freewheeling}+{drop})/{span},({freewheeling}+{off_drop})/({span}+{off_drop}))"
    valley, from_valley = number(p["valley_limit"]), _time_to_turn_off(p, f"({command}-{number(p['valley_limit'])})", rise)
    level, floor = f"{highest}-{slope}*{_used_ramp(scope, p)}", number(p["minimum_peak"])
    peak = _once_forced(scope, p, _larger(level, floor, fine), level)
    if counts_on_time(p):
        from_valley = f"min({from_valley},{number(p['maximum_on'] / cycle)})"
        # No pulse begins above the valley limit, so one that the maximum on-time ends can stop short of the turn-off level
        # and of the least peak.
        peak = f"min({peak},{valley}+{rise}*{pulse})"
    from_valley = _larger(duty, from_valley, _FINE_SHARE)
    # The node itself can be negative while Newton's method is still searching.
    rising = f"max({rise},{number(cycle * _LEAST_RAMP_V / inductor.parameters['value'])})"
    from_zero = f"max({_time_to_turn_off(p, command, rising)},{floor}/{rising})"
    return [
        *(_opened_loops(scope, p, diode) if counts_on_time(p) else [_define(scope, "drop", diode)]),
        _define(scope, "offdrop", stretched),
        _define(scope, "duty", f"min(max({volt_seconds},{_SMALLEST_DUTY}),1)"),
        _define(scope, "rise", (f"{number(cycle)}*max({supply}-{current}*{high}-{node},{_LEAST_RAMP_V})"
                               f"/{_inductance(scope, inductor)}")),
        _define(scope, "pulse", _once_forced(scope, p, _smaller(from_zero, from_valley, _FINE_SHARE), from_valley)),
        _define(scope, "peak", peak),
        _define(scope, "centre", f"{scope.state('peak')}-0.5*{rise}*{pulse}"),
        *([_on_time(scope, p)] if counts_on_time(p) else []),
    ]


def _time_to_turn_off(p: dict, distance: str, rise: str) -> str:
    """Periods in which a current rises to the turn-off level, which slope compensation lowers from this distance above it."""
    ramp = p["slope_compensation"] * period(p)
    within = f"{distance}/({number(ramp)}+{rise})"
    if not counts_on_time(p):
        return within
    # Only the late share of the ramp goes on once a period has passed since the request.
    late = p.get("slope_after_period", 0.0)
    spared = number((1 - late) * ramp * (1 - pulse_lead(p)))
    return f"max({within},({distance}-{spared})/({number(late * ramp)}+{rise}))"


def _used_ramp(scope: Scope, p: dict) -> str:
    """How much of the slope compensation a pulse has used up when it ends, in periods of it."""
    if not counts_on_time(p):
        return f"min({scope.state('pulse')}+{number(pulse_lead(p))},1)"
    on, late = scope.state("ontime"), p.get("slope_after_period", 0.0)
    return f"(min({on},1)+{number(late)}*max({on}-1,0))" if late else f"min({on},1)"


def _on_time(scope: Scope, p: dict) -> str:
    """`ontime`, from the request of a pulse to its end, in periods. In dropout the period stretches around the shortest off-time."""
    cycle, duty, pulse = period(p), scope.state("duty"), scope.state("pulse")
    shortest = number(p["minimum_off"] / cycle)
    stretched = f"{duty}*{shortest}/max(min(1-{duty},{shortest}),{number(1 - maximum_duty(p))})"
    longer = f"max({stretched}-max({pulse},{duty}),0)"
    return _define(scope, "ontime", f"min({pulse}+{longer},{number(p['maximum_on'] / cycle)})+{number(pulse_lead(p))}")


def _pulse_supply(scope: Scope, p: dict) -> str:
    """The input voltage in the formulas of a pulse; see `_opened_loops`."""
    return scope.state("line") if counts_on_time(p) else scope.power("in")


def _opened_loops(scope: Scope, p: dict, diode: str) -> list[str]:
    """The diode drop and the input voltage of the pulses, `drop` and `line`, follow what they stand for within a tenth of a period.

    The formulas of a pulse depend on each other in two circles: through that drop, and through the input voltage, which the
    current of the pulse pulls down. On-times beyond one period make both steep. Within one instant such a circle can be
    without a solution that Newton's method finds, or the duty cycle cancels from its own equation and the solver divides by
    a rounding error. Then it gives up at any step size. In a short step these two levels stand still, so that a pulse
    depends on nothing but states.
    """
    lines = []
    for label, target in (("drop", diode), ("line", scope.power("in"))):
        node = scope.name(label)
        lines += [f"c{node} {node} {scope.name('base')} 1u",
                  f"b{node} 0 {node} i=1u*{number(p['switching_frequency'] / _LAG_PERIODS)}*({target}-{scope.state(label)})",
                  f"r{node} {node} 0 1g"]
    return lines


def _returned_ramp(scope: Scope, pins: Pins, p: dict, output_held: bool, declared_output: str | None) -> list[str]:
    """`returned`, the ramp that the last pulses had used up, averaged over slope_recovery of them, in periods of it.

    Only pulses change it, so a converter that is off keeps it, as the switching form does. `declared_output` is the output
    if its voltage is declared. Without a held inductor the run starts settled. An AC analysis solves that branch too, so it
    has the true rate, except that one without any pulses would leave the level open.
    """
    node, level, run = scope.name("returned"), scope.state("returned"), scope.state("run")
    used, rate, pulses = f"min({scope.state('ontime')},1)", _pulse_rate(scope, p), number(p["slope_recovery"])
    start = f"1u*max({rate},{number(_LEAST_RATE * p['switching_frequency'])})*({run}*{used}-{level})/{pulses}"
    if output_held:
        start = f"1m*({returned_at_start(scope, pins, declared_output)}-{level})"
    return [f"c{node} {node} {scope.name('base')} 1u",
            f"b{node} 0 {node} i=time>0 ? 1u*{run}*{rate}*({used}-{level})/{pulses} : {start}",
            f"r{node} {node} 0 1g"]


def _activity(scope: Scope, pins: Pins, p: dict, output_held: bool) -> list[str]:
    """Share of the clock pulses used. At time zero there are none into an output of declared voltage."""
    share = _pulse_share(scope, pins, p)
    return [_define(scope, "activity", f"time>0 ? {share} : 0" if output_held else share)]


def _pulse_share(scope: Scope, pins: Pins, p: dict) -> str:
    """Falls from 1 to 0 as feedback rises by light_load_rise at an idle command. Forced PWM skips no pulse."""
    reference = number(p["reference"])
    excess = (f"({scope.volts(pins.feedback)}-{reference}*{scope.state('ss')})"
              f"/{number(p['reference'] * p['light_load_rise'])}")
    peak = p["minimum_peak"]
    command = f"{number(p['current_gain'])}*{scope.state('cmp')}"
    idle = f"min(max(({number(peak)}-{command})/{number((1 - IDLE_COMMAND) * peak * 0.8)},0),1)"
    return _once_forced(scope, p, f"1-min(max({excess},0),1)*{idle}", "1")


def _switch_node(scope: Scope, pins: Pins, p: dict, inductance: float, output_held: bool) -> list[str]:
    """The average current fed to the switch pin, the body diodes, and the sampling capacitance behind it."""
    node, averaged = scope.name("sw"), scope.name("swx")
    phase = scope.name("phase")
    duty, pulse, centre = (scope.state(label) for label in ("duty", "pulse", "centre"))
    average, reverse = f"{centre}*{_smaller(f'{pulse}/{duty}', '1', _FINE_SHARE)}", []
    if p["forced_pwm"]:
        reverse = [_define(scope, "asked", average), *_time_at_reverse_limit(scope, p)]
        average = _above_reverse_limit(scope, p, scope.state("asked"))
    delivered = f"{scope.state('activity')}*{_carried(scope, p, scope.state('flow'))}"
    if not output_held:
        delivered = f"({delivered}-{_operating_point_aid(scope, pins, p)})"
    sampling = period(p)**2 / (math.pi**2 * inductance)
    return [
        *reverse,
        _define(scope, "flow", average),
        _define(scope, "reach", _highest_pin_voltage(scope, p, inductance)),
        *_current_limit(scope, p),
        # What the two switches carry, before `_strength` fades the stage out at a low input. The body diodes carry the
        # rest of the inductor current past them.
        _define(scope, "switched", f"{running_share(scope)}*{delivered}"),
        f"b{node} {scope.ground} {node} i={_strength(scope, p)}^2*{scope.state('switched')}",
        *_damping(scope, p, math.sqrt(inductance / sampling)),
        f"c{averaged} {averaged} {scope.ground} {number(sampling)}",
        f"r{node} {node} {scope.ground} 1e8",
        *_diode(scope, "below", scope.ground, node, (scope.ground, node), p),
        # The input takes this current back, see `_input`.
        *_diode(scope, "back", node, scope.name("in"), (node, scope.ground), p),
        # Measure at a copy of the pin voltage and deliver exactly that current to the pin. In series
        # with the coil, the solver can lose the small sensed current to rounding on short steps.
        f"e{phase} {phase} {scope.ground} {pins.switch} {scope.ground} 1",
        f"vinductorz{scope.index} {node} {phase} 0",
        f"f{phase} {scope.ground} {pins.switch} vinductorz{scope.index} 1",
    ]


def _strength(scope: Scope, p: dict) -> str:
    """Fades the stage out below half of the lock-out, where the comparator has not noticed the missing input yet."""
    return f"min(max({scope.power('in')}/{number(_FADED * p['uvlo_falling'])},0),1)"


def _carried(scope: Scope, p: dict, wanted: str) -> str:
    """The part of a current that the two switches can carry.

    The high side cannot lift the pin above the input less its drop, and while running the low
    side holds it near ground against the inductor current. The limits are lines with the slopes of
    the two resistances, which cross once, far outside this range. The steeper one has the last word,
    so that Newton's method returns from beyond that point instead of cycling.
    """
    highest, fine = _highest_flow(scope, p), 1e-3 * p["peak_limit"]
    lowest = f"-{scope.power('sw')}/{number(p['low_resistance'])}"
    if p["low_resistance"] < p["high_resistance"]:
        return _larger(_smaller(wanted, highest, fine), lowest, fine)
    return _smaller(_larger(wanted, lowest, fine), highest, fine)


def _least_average(scope: Scope, p: dict) -> str:
    """The most negative average current: none, or in forced PWM that of a ripple whose valley is at the reverse limit."""
    return _once_forced(scope, p, "0", f"{number(reverse_limit(p))}+0.5*{scope.state('rise')}*{scope.state('duty')}")


def _above_reverse_limit(scope: Scope, p: dict, average: str) -> str:
    """Hold the average current of forced PWM where its valley does not pass the reverse limit.

    While the operating point is solved this acts only once the inductor current is beyond that limit.
    Elsewhere it would take away the slope that leads Newton's method to regulation.
    """
    least = _least_average(scope, p)
    beyond = f"min(max(({least}-{scope.current('inductor')})/{number(_AID_END_FORCED * p['peak_limit'])},0),1)"
    bounded = _larger(average, least, 1e-3 * p["peak_limit"])
    return f"({average}+(time>0 ? 1 : {beyond})*({bounded}-{average}))"


def _beyond_reverse_limit(scope: Scope, p: dict) -> str:
    """From 0 to 1 as the command asks for more reverse current than the limit allows."""
    return f"min(max(({_least_average(scope, p)}-{scope.state('asked')})/{number(_REVERSE_MARGIN * p['peak_limit'])},0),1)"


def _time_at_reverse_limit(scope: Scope, p: dict) -> list[str]:
    """Passes 1 V when the converter has stayed at its reverse limit for too long; see `guards`.

    The low side then turns off at a fixed current without slope compensation. Below a duty cycle of one half its pulses
    alternate, and their average is not that of a regular pattern.
    """
    limited = f"({_beyond_reverse_limit(scope, p)}>0.5 ? 1 : 0)"
    return elapsed(scope, "reversed", limited, _LONGEST_REVERSE * period(p), 3 * period(p), start=f"1.1*{limited}")


def _highest_flow(scope: Scope, p: dict) -> str:
    """Average current that the switches can carry at the maximum duty cycle."""
    share = maximum_duty(p)
    resistance = share * p["high_resistance"] + (1 - share) * p["low_resistance"]
    return f"(({scope.state('reach')}-{scope.power('sw')})/{number(resistance)})"


def _highest_pin_voltage(scope: Scope, p: dict, inductance: float) -> str:
    """Average voltage that the switch pin reaches at the maximum duty cycle without a current.

    With diode emulation the low side takes nothing back. The voltage then rises to the input as the inductor runs empty
    in every off-time, and only an output above the input drives a current back, through the high side. This follows the
    inductor current and not the pin voltage. A flat piece in the current of the stage would send Newton's method back
    and forth.
    """
    share, diode, supply = maximum_duty(p), _diode_volt_seconds(p) / (p["maximum_on"] + p["minimum_off"]), _pulse_supply(scope, p)
    reached = f"{number(share)}*{supply}-{number(diode)}"
    if p["forced_pwm"]:
        return reached
    gap = f"({number(1 - share)}*max({supply},0)+{number(diode)})"
    # The largest average of pulses that begin and end at zero, per volt of that gap.
    pulses = 0.5 * p["maximum_on"] * share / inductance
    return f"{reached}+max({gap}-max({scope.current('inductor')},0)/{number(pulses)},0)"


def _current_limit(scope: Scope, p: dict) -> list[str]:
    """The amplifier asks for the peak limit and gets it. In dropout the switches carry less than that."""
    if not p["short_circuit_voltage"]:
        return []
    spare = f"({_highest_flow(scope, p)}-{scope.state('flow')})/{number(_FLOOR_MARGIN * p['minimum_peak'])}"
    return [_define(scope, "limited", f"{limit_demand(scope, p)}*min(max({spare},0),1)")]


def _damping(scope: Scope, p: dict, impedance: float) -> list[str]:
    """Resistance between the switch node and the sampling capacitance.

    The sampling resonance belongs to continuous conduction at the fixed frequency. A pulse that
    starts from zero current remembers nothing of the previous one, so the resonance is damped
    when pulses are skipped, shortened, stretched or held at the minimum peak, and while the
    converter is off.
    """
    node, averaged = scope.name("sw"), scope.name("swx")
    duty, pulse = scope.state("duty"), scope.state("pulse")
    sampled = f"{running_share(scope)}*{scope.state('activity')}*min({pulse}/{duty},{duty}/{pulse})"
    above_floor = f"min({number(1 / _FLOOR_MARGIN)}*({scope.state('peak')}/{number(p['minimum_peak'])}-1),1)"
    sampled += f"*{_once_forced(scope, p, above_floor, '1')}"
    # At the reverse limit the current ends each pulse of the low side at once, so nothing may swing past the limit.
    limited = f"+{_REVERSE_DAMPING}*{_beyond_reverse_limit(scope, p)}" if p["forced_pwm"] else ""
    resistance = f"{number(impedance)}*({_CONTINUOUS_DAMPING}+{_INTERRUPTED_DAMPING}*(1-{sampled}){limited})"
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
    vanishes at every solution, so it changes neither the operating point nor an AC analysis: at the
    amplifier's own balance, in the light-load band, and with the command at its limit in dropout or
    overload. Another source that holds the output above that band would feed the aid. So the aid ends
    where the stage itself could not take up more current.
    """
    reference = p["reference"]
    stiffness = f"{number(_AID_STIFFNESS * p['peak_limit'] / reference)}"
    ceiling = f"{scope.volts(pins.feedback)}-{number(reference)}*({scope.state('ss')}+{number(p['light_load_rise'])})"
    excess, shortfall = _beyond(ceiling, _AID_KNEE * reference), _shortfall(scope, pins, p)
    limited = f"({scope.state('amp')}<{number(highest_command(p))} ? 1 : 0)"
    end = (_AID_END_FORCED if p["forced_pwm"] else _AID_END) * p["peak_limit"]
    taken = f"({scope.current('inductor')}-{_least_average(scope, p)})/{number(end)}"
    return f"(time>0 ? 0 : {stiffness}*({excess}*min(max(0.5+{taken},0),1)-{limited}*{shortfall}))"


def _command_aid(scope: Scope, pins: Pins, p: dict) -> list[str]:
    """Move the command through the range where slope compensation holds the current at its minimum peak.

    The current does not depend on the command there, which leaves Newton's method without a
    direction. No operating point below regulation lies inside that range.
    """
    if p["forced_pwm"]:
        return []
    node, peak = scope.name("amp"), p["minimum_peak"]
    slope = number(p["slope_compensation"] * period(p))
    pulse = f"(min({scope.state('duty')},{number(peak)}/{scope.state('rise')})+{number(pulse_lead(p))})"
    if recovers(p):
        pulse = f"({pulse}-{scope.state('returned')})"
    end = f"({number(peak)}+{slope}*{pulse})/{number(p['current_gain'])}"
    missing = _beyond(f"{end}-{scope.state('amp')}", 0.02 * peak / p["current_gain"])
    below = f"min({_shortfall(scope, pins, p)}/{number(0.01 * p['reference'])},1)"
    return [f"b{node}aid 0 {node} i=time>0 ? 0 : {number(10 / p['compensation_resistance'])}*{missing}*{below}"]


def _shortfall(scope: Scope, pins: Pins, p: dict) -> str:
    """Feedback voltage missing to the amplifier's balance."""
    offset = f"{scope.state('amp')}/{number(p['amplifier_gm'] * p['amplifier_resistance'])}"
    balance = f"{number(p['reference'])}*{scope.state('ss')}-{offset}"
    return _beyond(f"{balance}-{scope.volts(pins.feedback)}", _AID_KNEE * p["reference"])


def _negative_diode(current: str) -> str:
    """A body diode can conduct only forward. Allow 1 pA for roundoff at zero."""
    return f"{current} < -1e-12"


def _stale_drive(scope: Scope, p: dict) -> str:
    """A stopped stage multiplies its drive by zero, even if the diodes still carry current."""
    stopped = f"{running_share(scope)}==0"
    driven = f"abs({scope.state('switched')})>{number(p['peak_limit'])}"
    return f"(time<=0 ? ({stopped} && {driven}) : 0)"


def _plausibility(scope: Scope, pins: Pins, p: dict, output_held: bool) -> list[str]:
    """Above 1 at an impossible operating point or a wrong-way diode current at any time; see `guards`.

    The solver accepts a point when its last step was small, which also happens on the way. A running converter
    delivers nothing into an output above its set point, takes back no more than it can, and leaves the output low
    only at the limit of its amplifier. No node of it lies far above the input or below ground. It never gives off more
    power than it takes in.
    """
    current, node, supply = scope.state("switched"), scope.power("sw"), scope.power("in")
    least, fine = _least_average(scope, p), number((_ACCEPTED_FORCED if p["forced_pwm"] else _ACCEPTED) * p["peak_limit"])
    band = _LARGE_ERROR + (0 if p["forced_pwm"] else p["light_load_rise"])
    high = f"{scope.volts(pins.feedback)}>{number(p['reference'])}*({scope.state('ss')}+{number(band)})"
    fed = f"({high} ? ({current}-{least})/{fine} : 0)"
    returned = f"({node}<{supply} ? ({least}-{current})/{fine} : 0)"
    created = (f"({node}*{scope.current('inductor')}-{supply}*{scope.current('input')})"
               f"/({number(_CREATED * p['peak_limit'])}*max({supply},1))")
    left_low = (f"(({scope.state('amp')}<{number(0.99 * highest_command(p))}"
                f" && {_shortfall(scope, pins, p)}>{number(_LARGE_ERROR * p['reference'])}) ? 2 : 0)")
    outside = f"max(max({node}-{supply},0-{node}),0-{supply})/{number(5 * p['diode_voltage'])}"
    broken = f"max({scope.state('run')}*max(max({fed},{returned}),{left_low}),max({outside},{created}))"
    # Near the rounded onset the solver can accept a negative current. Measure the distance from onset
    # rather than ground. Keep it below the guard threshold on a valid step; magnify it on a wrong one
    # so even a small change makes the solver iterate again. Check both diodes even with a held output.
    onset = number(0.8 * p["diode_voltage"])
    excess = f"max(0-{node},{node}-{supply})-{onset}"
    witness = f"min(max(({excess})/{number(p['diode_voltage'])},0),0.5)"
    invalid = _negative_diode(f"min({scope.state('below')},{scope.state('back')})")
    monitor = f"({invalid} ? 2+1e6*({witness}) : {witness})"
    # Keep the result branches in place; only the operating-point predicate is lazy.
    checked = monitor if output_held else f"(time<=0 ? {broken}>1 : 0) ? 2 : {monitor}"
    return [_define(scope, "impossible", f"{_stale_drive(scope, p)} ? 2 : ({checked})")]


def _beyond(excess: str, knee: float) -> str:
    """The positive part of a quantity, starting with zero slope and linear beyond the knee."""
    positive = f"max({excess},0)"
    return f"({positive}^2/({positive}+{number(knee)}))"


def _diode(scope: Scope, label: str, anode: str, cathode: str, path: tuple[str, str], p: dict) -> list[str]:
    """A body diode with its declared voltage at the valley limit and a bounded conductance. The node shows its current.

    `path` are the two nodes between which the current flows.

    The solver checks the current of an exponential diode against 0.1% of the node voltage, which
    at tens of volts accepts operating points that are wrong by orders of magnitude.
    """
    onset = 0.8 * p["diode_voltage"]
    span = p["diode_voltage"] - onset
    drop = f"(v({anode},{cathode})-{number(onset)})/{number(span)}"
    return [_define(scope, label, f"{number(2 * p['valley_limit'])}*{_beyond(drop, 1.0)}"),
            *_small_current(scope.name(f"{label}d"), *path, scope.state(label), p)]


def _input(scope: Scope, pins: Pins, p: dict) -> list[str]:
    """Input current: the power at the switch pin and the losses, divided by the input voltage, and the bias.

    At every moment the input gives the power that the switches put into the pin, which is their own current times the
    voltage there, and losses that are never negative. So no state, no jump and no lag can create energy. A body diode is
    not a switch: its current takes its own way into the input. Pulses with gaps between them have a higher rms value and
    switch at a higher current for the same average.
    """
    supply, drawn, voltage, run = scope.name("in"), scope.name("drawn"), scope.power("in"), running_share(scope)
    duty, pulse, rise, centre = (scope.state(label) for label in ("duty", "pulse", "rise", "centre"))
    carried = f"abs({scope.state('switched')})"
    conducting = f"{scope.state('activity')}*min({pulse}/{duty},1)"
    # Without gaps the pulses stand on the inductor current, which is lower than commanded in dropout.
    level = f"max(min({centre},{carried}+(1-{conducting})*{centre}),0)"
    charge = (f"({number(p['switch_capacitance'])}*{voltage}+{number(p['gate_charge'])}"
              f"+{number(p['overlap_time'])}*{level})")
    edges = f"{_pulse_rate(scope, p)}*{charge}"
    resistance = f"({duty}*{number(p['high_resistance'])}+(1-{duty})*{number(p['low_resistance'])})"
    excess = f"max({carried}*({level}-{carried})+{conducting}*({rise}*{pulse})^2/12,0)"
    diodes = f"min(abs({scope.state('drop')}),abs({scope.state('offdrop')})*(1-{duty}))"
    given = f"{scope.state('switched')}*{scope.power('sw')}+({resistance}*{carried}+{diodes})*{carried}"
    conversion = f"{_strength(scope, p)}*({given})/max({voltage},{number(_FADED * p['uvlo_falling'])})"
    # When a contact opens, Newton can jump between the two flat ends of the bias curve. Continue
    # its slope below zero only on an impossible iterate, which `_plausibility` refuses if it persists.
    recover = f"time>0 && {_negative_diode(scope.state('back'))}"
    return [
        f"e{supply} {supply} {scope.ground} {pins.vin} {scope.ground} 1",
        # Measured beside the net, where the capacitors of the board cannot round it.
        # On a divergent DC iterate the derivative of either power quotient can overflow
        # before division. Skip that iterate's demand only where the guard refuses it.
        (f"b{drawn} {scope.ground} {drawn} i={_stale_drive(scope, p)} ? 0 : {conversion}-{scope.state('back')}"
         f"+min(({recover} ? {voltage} : max({voltage},0)),1)*({number(p['shutdown'])}+{run}*({number(p['quiescent'] - p['shutdown'])}"
         f"+{edges}+{resistance}*{excess}/max({voltage},1)))"),
        f"vinputz{scope.index} {drawn} {scope.ground} 0",
        f"f{supply} {pins.vin} {scope.ground} vinputz{scope.index} 1",
    ]


def _pulse_rate(scope: Scope, p: dict) -> str:
    """Pulses per second: fewer while pulses are skipped, in dropout, and while the valley limit stretches the period."""
    duty, pulse = scope.state("duty"), scope.state("pulse")
    dropout = f"min((1-{duty})*{number(period(p) / p['minimum_off'])},1)"
    # In dropout the amplifier asks for long pulses too, but the valley limit acts only on a current that reaches it.
    below = f"min(max({number(1 / _VALLEY_MARGIN)}*(1-abs({scope.current('inductor')})/{number(p['valley_limit'])}),0),1)"
    valley = f"max(min({duty}/{pulse},1),{below})"
    # A pulse beyond one period that ends with the maximum on-time stretches the period for both reasons, but only once.
    longer = f"min({dropout},{valley})" if counts_on_time(p) else f"{dropout}*{valley}"
    return f"{number(p['switching_frequency'])}*{scope.state('activity')}*{longer}"


def _step_control(scope: Scope, pins: Pins, p: dict) -> list[str]:
    """Unconnected capacitors that make the solver resolve the regulation error near the set point.

    ngspice accepts an error of almost 1% of a voltage per step. At the edge of dropout that is as
    much as the headroom, and with coarse steps the output then oscillates although the converter
    does not, or by far too much. A capacitor whose voltage is a phase of the error limits how far
    the error may move in one step. The coarse phase keeps a step from skipping a turn of the fine one.
    The resistors let the feedback voltage jump, which no step could resolve.
    """
    reference, lines = p["reference"], []
    error = f"{scope.volts(pins.feedback)}-{number(reference)}*{scope.state('ss')}"
    near = f"min(max({error},{number(-_WATCHED_RANGE * reference)}),{number(_WATCHED_RANGE * reference)})"
    for share in _WATCHED_ERRORS:
        for wave in ("sin", "cos"):
            node = scope.name(f"{wave}{share * 1000:.0f}")
            lines += [f"b{node} {node} 0 v={wave}({running_share(scope)}*{near}/{number(share * reference)})",
                      f"r{node} {node} {node}x 1k", f"c{node} {node}x 0 1n"]
    return lines
