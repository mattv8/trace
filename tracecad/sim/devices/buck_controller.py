"""Controller shared by the switching and averaged peak-current-mode step-down models.

Both forms read one declared parameter set, so a board can be solved cycle by cycle over a short
window and as its average over seconds with the same regulator. Values are in SI units and
currents refer to the inductor. The inductor, capacitors, divider and feed-forward capacitor are
circuit parts, never parameters.
"""

import math
from dataclasses import dataclass
from typing import NamedTuple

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
    "hiccup_on": (1e-6, 10),
    "hiccup_off": (1e-6, 10),
    "initial_load": (0, 100),
}
_ORDERED = (
    ("uvlo_falling", "uvlo_rising"),
    ("enable_falling", "enable_rising"),
    ("minimum_peak", "peak_limit"),
    ("valley_limit", "peak_limit"),
    ("zero_cross", "minimum_peak"),
    ("dead_time", "minimum_on"),
    ("dead_time", "minimum_off"),
    ("minimum_on", "maximum_on"),
    ("short_circuit_voltage", "reference"),
)
IDLE_COMMAND = 0.9  # Parks the command just below the light-load peak while pulses are skipped.
_CLAMP_STIFFNESS = 1000.0
_SOFT_START_RESET_S = 20e-6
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
    """Internal names and voltages of one converter instance."""

    index: int
    ground: str

    def name(self, label: str) -> str:
        return f"buck{label}z{self.index}"

    def volts(self, node: str) -> str:
        return f"v({node},{self.ground})"

    def state(self, label: str) -> str:
        """Voltage of an internal node."""
        return self.volts(self.name(label))

    def current(self, observable: str) -> str:
        """Current through one of the converter's observable branches."""
        return f"i(v{observable}z{self.index})"

    def latch(self, label: str, *, high: str, low: str) -> list[str]:
        """One bit of memory: `high` may clear it while it is 1 and `low` may set it while it is 0.

        Memory lives in the hysteresis of a switch, so a flip takes effect in the time step that
        detects it and needs no state capacitor.
        """
        node, control = self.name(label), self.name(f"{label}x")
        return [
            (f"b{control} {control} {self.ground} v={self.state(label)}>0.5 ? (({high}) ? {_CLEAR} : {_HOLD})"
            f" : (({low}) ? {_SET} : {_HOLD})"),
            f"s{node} {self.name('one')} {node} {control} {self.ground} {self.name('hold')}",
            f"r{node} {node} {self.ground} 1meg",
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
    if p["minimum_on"] + p["minimum_off"] >= period(p):
        raise ValueError("converter minimum on and off times must fit in one period")


def period(p: dict) -> float:
    return 1 / p["switching_frequency"]


def maximum_duty(p: dict) -> float:
    """Duty cycle left when the on-time stretches in dropout."""
    return p["maximum_on"] / (p["maximum_on"] + p["minimum_off"])


def highest_command(p: dict) -> float:
    """Amplifier output that commands the peak current limit."""
    return p["peak_limit"] / p["current_gain"]


def controller_lines(scope: Scope, pins: Pins, p: dict) -> list[str]:
    """Supply and enable supervision, soft start, error amplifier and short-circuit restart.

    The power stage reads the nodes `run` (0 or 1), `ss` (0 to 1) and `cmp`, the amplifier output.
    """
    return [*_supervision(scope, pins, p), *_soft_start(scope, p), *_amplifier(scope, pins, p)]


def _supervision(scope: Scope, pins: Pins, p: dict) -> list[str]:
    one, supplied, enabled, run = (scope.name(label) for label in ("one", "supplied", "enabled", "run"))
    supply_sense, enable_sense = scope.name("uvsense"), scope.name("ensense")
    return [
        f"v{one} {one} {scope.ground} 1",
        f".model {scope.name('hold')} sw(ron=1 roff=1e12 vt=0 vh=0.01)",
        *_sensed(scope, supply_sense, pins.vin),
        f"s{supplied} {one} {supplied} {supply_sense} {scope.ground} {scope.name('uvlo')}",
        _threshold_model(scope.name("uvlo"), p["uvlo_rising"], p["uvlo_falling"]),
        *_sensed(scope, enable_sense, pins.enable),
        f"s{enabled} {supplied} {enabled} {enable_sense} {scope.ground} {scope.name('enable')}",
        _threshold_model(scope.name("enable"), p["enable_rising"], p["enable_falling"]),
        f"r{run} {run} {scope.ground} 100meg",
        *(_restart(scope, pins, p) if p["short_circuit_voltage"] else [f"r{enabled} {enabled} {run} 1"]),
    ]


def _sensed(scope: Scope, node: str, pin: str) -> list[str]:
    """A comparator input behind a filter of 1 us.

    It ignores switching spikes at the pin, and keeps unconverged solver iterates from flipping the
    comparator, which remembers its state.
    """
    return [f"r{node} {pin} {node} 1k", f"c{node} {node} {scope.ground} 1n"]


def _threshold_model(name: str, rising: float, falling: float) -> str:
    return (f".model {name} sw(ron=1 roff=1e12 vt={number((rising + falling) / 2)}"
            f" vh={number((rising - falling) / 2)})")


def _restart(scope: Scope, pins: Pins, p: dict) -> list[str]:
    """Pause for hiccup_off when feedback is below the trip voltage after hiccup_on of running."""
    shorted = f"{scope.volts(pins.feedback)}<{number(p['short_circuit_voltage'])}"
    run, closed = scope.name("run"), scope.name("closed")
    return [
        f"s{run} {scope.name('enabled')} {run} {scope.name('one')} {scope.name('paused')} {closed}",
        f".model {closed} sw(ron=1 roff=1e12 vt=0.5 vh=0)",
        # Not while the operating point is solved: its first iterates start from a discharged output.
        *scope.latch("paused", high=f"{scope.state('pause')}>1",
                     low=f"time>1p && {shorted} && {scope.state('active')}>1"),
        *_elapsed(scope, "active", scope.state("run"), p["hiccup_on"]),
        *_elapsed(scope, "pause", scope.state("paused"), p["hiccup_off"]),
    ]


def _elapsed(scope: Scope, label: str, condition: str, duration: float) -> list[str]:
    """A timer that passes 1 V once the condition has held for the duration, and resets without it."""
    node, level = scope.name(label), scope.state(label)
    charging = f"{condition}*min(max((1.1-{level})*10,0),1)/{number(duration)}"
    resetting = f"(1-{condition})*{level}/{number(min(duration, 1e-3) / 10)}"
    return _state(scope, node, f"{charging}-{resetting}", f"1.1*{condition}")


def _state(scope: Scope, node: str, rate: str, settled: str) -> list[str]:
    """A slow state in volts: its rate per second, and the level it has settled to at the operating point.

    The rates saturate, which Newton's method cannot solve from a distance, so the operating point
    uses the settled level instead.
    """
    level = scope.volts(node)
    return [
        f"c{node} {node} {scope.ground} 1u",
        f"b{node} {scope.ground} {node} i=time>0 ? 1u*({rate}) : 1m*({settled}-{level})",
        f"r{node} {node} {scope.ground} 1g",
    ]


def _soft_start(scope: Scope, p: dict) -> list[str]:
    level, run = scope.state("ss"), scope.state("run")
    rising = f"{run}*min(max((1-{level})*100,-1),1)/{number(p['soft_start'])}"
    return _state(scope, scope.name("ss"), f"{rising}-(1-{run})*{level}/{_SOFT_START_RESET_S}", run)


def _amplifier(scope: Scope, pins: Pins, p: dict) -> list[str]:
    output, integrator, level, run = (scope.name("cmp"), scope.name("cmpx"), scope.state("cmp"), scope.state("run"))
    highest = highest_command(p)
    lowest = -0.5 * highest if p["forced_pwm"] else IDLE_COMMAND * p["minimum_peak"] / p["current_gain"]
    error = f"({number(p['reference'])}*{scope.state('ss')}-{scope.volts(pins.feedback)})"
    clamp = number(_CLAMP_STIFFNESS / p["compensation_resistance"])
    return [
        (f"b{output} {scope.ground} {output} i={run}*{number(p['amplifier_gm'])}*{error}"
        f"+{clamp}*(min(max({level},{number(lowest)}),{number(highest)})-{level})-(1-{run})*{clamp}*{level}"),
        f"r{output} {output} {scope.ground} {number(p['amplifier_resistance'])}",
        f"r{integrator} {output} {integrator} {number(p['compensation_resistance'])}",
        f"c{integrator} {integrator} {scope.ground} {number(p['compensation_capacitance'])}",
        f"c{output} {output} {scope.ground} {number(p['compensation_hf_capacitance'])}",
    ]
