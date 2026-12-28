"""Independent references for the step-down converter models.

Nothing here uses the package or ngspice. `simulate` is an event-driven solver: between switching
events the converter is linear, so each interval is propagated with exact matrix exponentials and
events are roots of those exact expressions. `loop_gain` is the sampled-data small-signal result
for peak current control (R. B. Ridley, "A new, continuous-time model for current-mode control",
IEEE Trans. Power Electronics 6(2), 1991). The remaining functions are textbook closed forms
(R. W. Erickson and D. Maksimovic, "Fundamentals of Power Electronics").
"""

import math
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

_NOW = 1e-15  # Times closer than this are the same instant.


@dataclass(frozen=True)
class Plant:
    """Power stage, output network and load. The load is a resistance plus a current demand."""

    vin: float
    inductance: float
    winding_ohm: float
    capacitance: float
    esr_ohm: float
    load_ohm: float
    top_ohm: float
    bottom_ohm: float
    load_a: float = 0.0
    feedforward_f: float = 1e-14  # Zero would make the state matrix singular.
    high_ohm: float = 1e-3
    low_ohm: float = 1e-3
    diode_v: float = 0.7


@dataclass(frozen=True)
class Control:
    """Fixed-frequency peak current control with a transconductance amplifier."""

    frequency: float
    reference: float
    gm: float
    output_ohm: float
    compensation_ohm: float
    compensation_f: float
    rolloff_f: float
    current_gain: float
    slope: float
    valley_limit: float
    minimum_peak: float
    zero_cross: float
    minimum_on: float  # Shortest and longest time the switch node is high, and the shortest time it is low.
    minimum_off: float
    maximum_on: float
    rise_delay: float  # From the request of a pulse to the rise of the switch node.
    fall_delay: float  # From the end of a pulse until the low side conducts.
    recovery_pulses: float = 0.0  # The command gets back the ramp of that many earlier pulses, averaged.
    late_slope: float = 0.0  # Share of the slope that goes on after one period.

    @property
    def period(self) -> float:
        return 1 / self.frequency


@dataclass(frozen=True)
class Pulse:
    """One high-side pulse and the inductor current at both ends."""

    start: float
    stop: float
    valley: float
    peak: float


@dataclass(frozen=True)
class Trajectory:
    pulses: list[Pulse]
    time: np.ndarray
    output: np.ndarray

    def mean_output(self, start: float, stop: float) -> float:
        inside = (self.time >= start) & (self.time <= stop)
        time = self.time[inside]
        return float(np.trapezoid(self.output[inside], time) / (time[-1] - time[0]))


# State order: inductor current, output capacitor, amplifier output, integrator, feed-forward capacitor.
_CURRENT, _OUTPUT, _COMMAND, _INTEGRATOR, _FEEDFORWARD = range(5)


class _Path:
    """Exact solution of x' = A x + b for one conduction path, prepared once."""

    def __init__(self, matrix: np.ndarray, drive: np.ndarray):
        self.steady = -np.linalg.solve(matrix, drive)
        self.rates, self.modes = np.linalg.eig(matrix)
        self.inverse = np.linalg.inv(self.modes)

    def at(self, state: np.ndarray, elapsed: float) -> np.ndarray:
        weights = self.inverse @ (state - self.steady)
        return (self.modes @ (weights * np.exp(self.rates * elapsed))).real + self.steady


class _Stage:
    """One plant with its four conduction paths: high side, low side, body diode, and no current."""

    def __init__(self, plant: Plant, control: Control):
        self.plant, self.control = plant, control
        # The output node sees the inductor, the capacitor, the load and the divider branch.
        total = 1 / plant.esr_ohm + 1 / plant.load_ohm + 1 / plant.bottom_ohm
        self.output_row = np.zeros(5)
        self.output_row[_CURRENT] = 1 / total
        self.output_row[_OUTPUT] = 1 / (plant.esr_ohm * total)
        self.output_row[_FEEDFORWARD] = 1 / (plant.bottom_ohm * total)
        self.output_shift = -plant.load_a / total
        self.paths = {
            "high": self._path(plant.vin, plant.high_ohm),
            "low": self._path(0.0, plant.low_ohm),
            "diode": self._path(-plant.diode_v, 0.0),
            "idle": self._path(None, 0.0),
        }

    def output(self, state: np.ndarray) -> float:
        return float(self.output_row @ state + self.output_shift)

    def _path(self, source_v: float | None, series_ohm: float) -> _Path:
        plant, control = self.plant, self.control
        output, shift = self.output_row, self.output_shift
        feedback = output.copy()
        feedback[_FEEDFORWARD] -= 1
        matrix, drive = np.zeros((5, 5)), np.zeros(5)
        if source_v is None:
            matrix[_CURRENT, _CURRENT] = -control.frequency  # Holds zero and keeps the matrix regular.
        else:
            matrix[_CURRENT] = -output / plant.inductance
            matrix[_CURRENT, _CURRENT] -= (plant.winding_ohm + series_ohm) / plant.inductance
            drive[_CURRENT] = (source_v - shift) / plant.inductance
        matrix[_OUTPUT] = output / (plant.esr_ohm * plant.capacitance)
        matrix[_OUTPUT, _OUTPUT] -= 1 / (plant.esr_ohm * plant.capacitance)
        drive[_OUTPUT] = shift / (plant.esr_ohm * plant.capacitance)
        matrix[_COMMAND] = -control.gm * feedback / control.rolloff_f
        matrix[_COMMAND, _COMMAND] -= (1 / control.output_ohm + 1 / control.compensation_ohm) / control.rolloff_f
        matrix[_COMMAND, _INTEGRATOR] += 1 / (control.compensation_ohm * control.rolloff_f)
        drive[_COMMAND] = control.gm * (control.reference - shift) / control.rolloff_f
        matrix[_INTEGRATOR, _COMMAND] = 1 / (control.compensation_ohm * control.compensation_f)
        matrix[_INTEGRATOR, _INTEGRATOR] = -matrix[_INTEGRATOR, _COMMAND]
        matrix[_FEEDFORWARD] = feedback / (plant.bottom_ohm * plant.feedforward_f)
        matrix[_FEEDFORWARD, _FEEDFORWARD] -= 1 / (plant.top_ohm * plant.feedforward_f)
        drive[_FEEDFORWARD] = shift / (plant.bottom_ohm * plant.feedforward_f)
        return _Path(matrix, drive)


def _first_zero(margin: Callable[[float], float], longest: float) -> float | None:
    """First time at which an initially positive margin reaches zero, by bracketing and bisection."""
    before = 0.0
    for after in np.linspace(0, longest, 9)[1:]:
        if margin(after) <= 0:
            for _ in range(60):
                middle = (before + after) / 2
                before, after = (middle, after) if margin(middle) > 0 else (before, middle)
            return (before + after) / 2
        before = after
    return None


class _Run:
    """Moves one state through the conduction paths and records what it passes."""

    def __init__(self, stages: list[tuple[float, _Stage]], state: np.ndarray):
        self.stages, self.state, self.time = stages, state, 0.0
        self.samples: list[tuple[float, float]] = []

    def follow(self, path: str, until: float, margin: Callable | None = None) -> bool:
        """Follow a path until a time, or until margin(state, time) is no longer positive."""
        while self.time < until - _NOW:
            if margin is not None and margin(self.state, self.time) <= 0:
                return True
            stage = [item for start, item in self.stages if start <= self.time + _NOW][-1]
            changes = [start for start, _ in self.stages if start > self.time + _NOW]
            end, origin, began = min([until, *changes]), self.state, self.time
            solution = stage.paths[path]
            event = None if margin is None else _first_zero(
                lambda dt, at=solution.at, x=origin, t=began: margin(at(x, dt), t + dt), end - began)
            duration = end - began if event is None else event
            for elapsed in np.linspace(0, duration, 9)[1:]:
                self.samples.append((began + elapsed, stage.output(solution.at(origin, elapsed))))
            self.state, self.time = solution.at(origin, duration), began + duration
            if event is not None:
                return True
        return False

    def freewheel(self, until: float) -> None:
        """Body diode until the current ends, then nothing."""
        if self.state[_CURRENT] > 0:
            self.follow("diode", until, lambda state, _: state[_CURRENT])
        if self.time < until - _NOW:
            self.state = self.state.copy()
            self.state[_CURRENT] = 0.0
            self.follow("idle", until)


def simulate(schedule: list[tuple[float, Plant]], control: Control, *, duration: float,
             output_v: float, command_a: float, first_clock: float) -> Trajectory:
    """Solve from a charged output and zero current; each plant applies from its start time.

    Valid while the command stays inside its limits and no pulse is skipped at light load.
    """
    command = command_a / control.current_gain
    start = np.array([0.0, output_v, command, command, output_v - control.reference])
    run = _Run([(begin, _Stage(plant, control)) for begin, plant in schedule], start)
    pulses: list[Pulse] = []
    # The pulses of a settled converter were this long before the start.
    # Each one replaces a small part of the average by its own ramp while it lasts.
    weight = -math.expm1(-1 / control.recovery_pulses) if control.recovery_pulses else 0.0
    clock, returned = first_clock, control.period * output_v / schedule[0][1].vin if control.recovery_pulses else 0.0
    run.freewheel(clock)
    while run.time < duration:
        requested = run.time
        run.freewheel(requested + control.rise_delay)
        began, valley = run.time, float(run.state[_CURRENT])

        def headroom(state: np.ndarray, time: float, since: float = requested, old: float = returned) -> float:
            on = time - since
            given = old + (min(on, control.period) - old) * weight
            slope = control.slope * (min(on, control.period) + control.late_slope * max(on - control.period, 0.0) - given)
            return max(control.current_gain * state[_COMMAND] - slope, control.minimum_peak) - state[_CURRENT]

        run.follow("high", began + control.minimum_on)
        run.follow("high", began + control.maximum_on, headroom)
        pulses.append(Pulse(began, run.time, valley, float(run.state[_CURRENT])))
        returned += (min(run.time - requested, control.period) - returned) * weight
        clock += control.period
        resume = max(clock, run.time + control.minimum_off - control.rise_delay)
        while clock + control.period <= resume:
            clock += control.period
        run.freewheel(run.time + control.fall_delay)
        if run.follow("low", resume, lambda state, _: state[_CURRENT] - control.zero_cross):
            run.freewheel(resume)
        run.follow("low", duration, lambda state, _: state[_CURRENT] - control.valley_limit)
        while clock + control.period <= run.time:
            clock += control.period
    table = np.array(run.samples)
    return Trajectory(pulses, table[:, 0], table[:, 1])


def dropout_voltage(vin: float, load_a: float, plant: Plant, control: Control) -> float:
    """Output when the switch node is high for the longest and low for the shortest time.

    The two times make up one period. The body diode conducts until the low side takes over, and
    again from the request of the next pulse until the node rises.
    """
    period = control.maximum_on + control.minimum_off
    share = control.maximum_on / period
    diode_v = plant.diode_v * (control.fall_delay + control.rise_delay) / period
    resistance = share * plant.high_ohm + (1 - share) * plant.low_ohm + plant.winding_ohm
    return share * vin - diode_v - load_a * resistance


def ripple_current(vin: float, output_v: float, inductance: float, frequency: float) -> float:
    return output_v * (1 - output_v / vin) / (inductance * frequency)


def ripple_voltage(ripple_a: float, duty: float, frequency: float, *, capacitance: float, esr_ohm: float) -> float:
    """Peak-to-peak ripple of a capacitor with series resistance carrying a triangular current."""
    phase = np.linspace(0, 1, 20001)
    current = np.where(phase < duty, phase / duty - 0.5, 0.5 - (phase - duty) / (1 - duty)) * ripple_a
    charge = np.concatenate([[0], np.cumsum((current[1:] + current[:-1]) / 2 * np.diff(phase))]) / frequency
    return float(np.ptp(charge / capacitance + esr_ohm * current))


def loop_gain(frequency: np.ndarray, plant: Plant, control: Control, output_v: float) -> np.ndarray:
    """Loop gain T(j2πf) of peak current control with Ridley's sampled current loop."""
    s = 2j * np.pi * np.asarray(frequency)
    duty = output_v / plant.vin
    compensation = 1 + control.slope * plant.inductance / (plant.vin - output_v)
    corner, damping = np.pi * control.frequency, compensation * (1 - duty) - 0.5
    sampling = 1 / (1 + s * np.pi * damping / corner + (s / corner)**2)
    load = 1 / (1 / plant.load_ohm + 1 / (plant.esr_ohm + 1 / (s * plant.capacitance)))
    source_conductance = damping * control.period / plant.inductance
    control_to_output = load * sampling / (1 + source_conductance * (load + plant.winding_ohm))
    integrator = control.compensation_ohm + 1 / (s * control.compensation_f)
    amplifier = control.gm / (1 / control.output_ohm + s * control.rolloff_f + 1 / integrator)
    upper = 1 / (1 / plant.top_ohm + s * plant.feedforward_f)
    divider = plant.bottom_ohm / (plant.bottom_ohm + upper)
    return control.current_gain * control_to_output * amplifier * divider


@dataclass(frozen=True)
class Margins:
    crossover_hz: float
    phase_deg: float
    gain_db: float


def margins(frequency: np.ndarray, gain: np.ndarray) -> Margins:
    magnitude = np.abs(gain)
    phase = np.degrees(np.unwrap(np.angle(gain)))
    phase -= 360 * np.round((phase[0] + 90) / 360)
    below = int(np.argmax(magnitude < 1))
    corner = slice(below - 1, below + 1)
    crossover = np.interp(0, -np.log(magnitude[corner]), np.log(frequency[corner]))
    beyond = np.nonzero(phase < -180)[0]
    gain_db = -20 * math.log10(magnitude[beyond[0]]) if len(beyond) else math.inf
    return Margins(math.exp(crossover), 180 + float(np.interp(crossover, np.log(frequency), phase)), gain_db)
