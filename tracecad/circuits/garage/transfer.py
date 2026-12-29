"""CI gate: a garage door command survives every change between accessory and USB supply.

Each case solves the built-in garage deck once and judges the solver's own
samples by the Lab checks plus the checks below. See examples/garage-controller/simulation/transfer-gate.md.
"""

import hashlib
import math
import time
from array import array
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise

from tracecad.cli import example
from tracecad.evidence import digest
from tracecad.sim import matrix

from . import model as garage
from .parts import ASSUMPTIONS, PARTS
from .rmt import pulses

SCOPE = ("CI regression gate on a simulated example board; it grants no manufacturing approval and "
         "does not replace the garage qualification runs")
CHANNEL = "door"
EVENT_S = garage._DISTURBANCE_S[0]
DECAY_S = ASSUMPTIONS["accessory_decay_time"].nominal
# The MCU has booted in every corner and the command has not started yet.
WATCH_FROM_S = garage.DRIVE_COMMAND_S - 0.05
CARRIED_FROM_S = EVENT_S - 0.05
# The new source recharges the rail storage before its current can equal the load.
SETTLING_S = 5e-3
LARGEST_STEP_S = 5e-4  # The deck does not let the solver take longer steps.
COMMAND_WIDTH_S, WIDTH_TOLERANCE_S = garage._PULSE_SPEC_S[CHANNEL], 1e-4
CONTACT_TOLERANCE_S = 10 * garage._STATE_TAU_S
SWITCHOVER_FACTOR = {"typical": 1, "doubled": 2}
# The samples of a correct run are at least ten times closer to the declared conditions than
# these tolerances, and the nearest wrong value of an axis is at least three times farther away.
SOURCE_TOLERANCE_V, LOAD_TOLERANCE, REGULATION_TOLERANCE = 1e-3, 0.01, 1e-3
TIMING_TOLERANCE_S = 1e-6
_RELEASE = PARTS["TPS3808G01"]["release_delay"]
# Earliest and latest credible change after the accessory event. The input capacitors
# carry the lightest load for at most 4.9 ms, a ramp ends after DECAY_S, and a returning
# supply must first start the buck and then outlast the monitor's release delay.
CHANGE_WINDOW_S = {
    "loss": (0.0, 0.01),
    "decay": (0.0, DECAY_S),
    "return": (_RELEASE.min, _RELEASE.max + PARTS["LMR36510A"]["soft_start_time"].max + 1e-3),
}
_SOURCES = {"buck": "i(Vmux1)", "USB": "i(Vmux2)"}

CASES = matrix.product_cases({
    "direction": tuple(CHANGE_WINDOW_S), "input_v": (12, 20, 30), "load_ma": (100, 500),
    "corner": garage.CORNERS, "switchover": tuple(SWITCHOVER_FACTOR),
})
WORST_IS = {
    "rail_min_v": "min", "rail_max_v": "max", "rail_low_margin_v": "min", "rail_high_margin_v": "min",
    "enable_ratio_min": "min", "change_delay_s": "max", "source_gap_s": "max",
    "command_lead_s": "min", "command_lag_s": "min", "contact_s": "min", "contact_timing_error_s": "max",
    "blocked_path_a": "max", "path_peak_a": "max", "reverse_path_a": "max", "idle_led_a": "max", "largest_step_s": "max",
    "rail_dip_indicator_v": "min", "break_step_s": "max", "release_error_s": "max", "takeover_delay_s": "max",
    "accessory_error_v": "max", "usb_error_v": "max", "load_error_a": "max", "buck_error_v": "max",
}


@dataclass(frozen=True)
class Transfer:
    """A declared case with the garage deck that is meant to show it."""

    axes: dict
    design: dict
    switchover_s: float
    settings: dict
    parameters: dict
    stimulus: dict
    stop_s: float

    @property
    def direction(self) -> str:
        return self.axes["direction"]

    @property
    def corner(self) -> str:
        return self.axes["corner"]

    @property
    def sources(self) -> tuple[str, str]:
        """Name the source before and after the required change."""
        return ("USB", "buck") if self.direction == "return" else ("buck", "USB")


@dataclass(frozen=True)
class Change:
    """When the selector decided, the last sample with current in the old path and the first in the new one."""

    decided_s: float
    held: int
    taken: int
    taken_s: float
    gap_s: float


@dataclass(frozen=True)
class Reading:
    """A declared condition with the samples that show it."""

    name: str
    unit: str
    samples: Sequence[int]
    measured: Sequence[float]
    declared: Sequence[float]
    tolerance: float


def set_up(axes: Mapping[str, matrix.AxisValue], design: dict | None = None) -> Transfer:
    """Set up one case of the matrix, on the example board unless another design is given."""
    volts, design, settings = axes["input_v"], design or example("garage-controller"), _settings(axes)
    stop = garage._duration(settings["scenario"], CHANNEL, pulses())
    parameters = garage._parameters(design, settings, axes["corner"])
    parameters["mux_switchover"] *= SWITCHOVER_FACTOR[axes["switchover"]]
    stimulus = garage._stimulus(settings, pulses(), stop)
    if axes["direction"] == "decay":
        stimulus["accessory"] = [(0.0, 0.0), (garage._EDGE_S, volts), (EVENT_S, volts), (EVENT_S + DECAY_S, 0.0),
                                 (stop + 1, 0.0)]
    elif axes["direction"] == "return":
        stimulus["accessory"] = [(0.0, 0.0), (EVENT_S, 0.0), (EVENT_S + garage._EDGE_S, volts), (stop + 1, volts)]
    declared_s = PARTS["TPS2116"]["switchover_time"].typ * SWITCHOVER_FACTOR[axes["switchover"]]
    return Transfer(dict(axes), design, declared_s, settings, parameters, stimulus, stop)


def deck(transfer: Transfer) -> str:
    return garage._deck(transfer.settings, transfer.parameters, transfer.stimulus, transfer.stop_s)


def solve(transfer: Transfer) -> garage._Run:
    """Solve one corner under the Lab's limits: 12 s per attempt and a third of a report's budget."""
    began = time.monotonic()
    try:
        data = garage._solve_robustly(deck(transfer), transfer.stop_s, began + garage._BUDGET_S / len(garage.CORNERS))
    except garage.LabUnavailable as error:
        if time.monotonic() - began >= garage._TIMEOUT_S:
            raise TimeoutError(f"no solution within the Lab's limit of {garage._TIMEOUT_S} s per solve") from error
        raise matrix.Unavailable(str(error)) from error
    if data.version == "unknown":
        raise matrix.Unavailable("ngspice did not report its version")
    return garage._Run(transfer.corner, data, transfer.parameters)


def judge(transfer: Transfer, run: garage._Run) -> tuple[dict[str, float], list[str]]:
    """Measure one solved transfer and name every requirement it breaks."""
    change, findings = _observe_change(transfer, run)
    metrics = {"samples": len(run.time)}
    for measured, broken in (
        _coverage(transfer, run), _conditions(transfer, run), _supply(run), _command(run, change),
        _break(transfer, run, change), _paths(transfer, run, change),
    ):
        metrics |= measured
        findings += broken
    return metrics, findings + _lab_findings(transfer, run)


def assess(transfer: Transfer) -> matrix.Outcome:
    run = solve(transfer)
    metrics, findings = judge(transfer, run)
    return metrics, findings, {
        "solver": f"{run.data.version} {matrix.solver_build()}", "method": run.data.method,
        "retried": "no" if run.data.method == garage._INTEGRATION[0] else f"yes, after {garage._INTEGRATION[0]} failed",
        "deck_sha256": _executed_deck_sha256(transfer, run.data.method), "waveform_sha256": _waveform_sha256(run.data),
    }


def evaluate(case: matrix.Case) -> matrix.Outcome:
    return assess(set_up(case.axes))


def identity() -> dict[str, str]:
    return {"scope": SCOPE, "design_sha256": digest(example("garage-controller")),
            "command_sha256": garage.capture_identity()["sha256"]}


def expected(case: matrix.Case) -> dict[str, list[str]]:
    """Digest the decks that can stand for a case: one for each integration method."""
    transfer = set_up(case.axes)
    return {"deck_sha256": [_executed_deck_sha256(transfer, method) for method in garage._INTEGRATION]}


GATE = matrix.Gate(
    title="Garage supply transfer", cases=CASES, evaluate=evaluate, timeout_s=garage._BUDGET_S, worst_is=WORST_IS,
    identity=identity, recorded=("environment", "method", "retried", "waveform_sha256"), expected=expected,
)


def _settings(axes: Mapping[str, matrix.AxisValue]) -> dict:
    return garage.GarageSettings(scenario="handover_command", voltage=axes["input_v"], load_ma=axes["load_ma"]).model_dump()


def _observe_change(transfer: Transfer, run: garage._Run) -> tuple[Change | None, list[str]]:
    """Find the one required change of source, or say what happened instead."""
    _, after = transfer.sources
    changes = [(moment, "buck" if rising else "USB")
               for moment, rising in garage._crossings(run.time, run.data["v(sel)"], 0.5) if moment >= WATCH_FROM_S]
    earliest, latest = CHANGE_WINDOW_S[transfer.direction]
    if [source for _, source in changes] != [after] or not earliest <= changes[0][0] - EVENT_S <= latest:
        seen = ", ".join(f"to {source} at {moment * 1e3:.3f} ms" for moment, source in changes) or "none"
        return None, [(f"Source change: expected one to {after} between {(EVENT_S + earliest) * 1e3:g} and"
                       f" {(EVENT_S + latest) * 1e3:g} ms, saw {seen}")]
    decided = changes[0][0]
    old, new = (run.data[_SOURCES[source]] for source in transfer.sources)
    first_new = next((i for i in range(bisect_right(run.time, decided), len(new)) if abs(new[i]) > garage._MUX_LEAK_A), None)
    if first_new is None:
        return None, [f"Supply paths: {after} never carried the load after the change at {decided * 1e3:.3f} ms"]
    last_old = max((i for i in range(first_new + 1) if abs(old[i]) > garage._MUX_LEAK_A), default=0)
    return Change(decided, last_old, first_new, run.time[first_new], run.time[first_new] - run.time[last_old]), []


def _coverage(transfer: Transfer, run: garage._Run) -> tuple[dict[str, float], list[str]]:
    largest, start = max((later - earlier, earlier) for earlier, later in pairwise(run.time))
    findings = []
    if largest > 1.01 * LARGEST_STEP_S:
        findings.append(f"Sample coverage: nothing for {largest * 1e3:.3f} ms after {start * 1e3:.3f} ms")
    if run.time[0] > LARGEST_STEP_S or not math.isclose(run.time[-1], transfer.stop_s, rel_tol=1e-6):
        findings.append(f"Sample coverage: {run.time[0]:g} to {run.time[-1]:g} s instead of 0 to {transfer.stop_s:g} s")
    return {"largest_step_s": largest}, findings


def _conditions(transfer: Transfer, run: garage._Run) -> tuple[dict[str, float], list[str]]:
    """Read sources, load and corner back from the samples, so that a run counts for its own case only."""
    metrics, findings = {}, []
    for reading in _readings(transfer, run):
        deviations = [(abs(value - wanted), run.time[i], value, wanted) for i, value, wanted in
                      zip(reading.samples, reading.measured, reading.declared, strict=True)]
        largest, moment, value, wanted = max(deviations, default=(math.inf, 0.0, math.nan, math.nan))
        if not largest <= reading.tolerance:
            findings.append(f"Declared conditions: {reading.name} is {value:.4g} {reading.unit} at {moment * 1e3:.3f} ms,"
                            f" declared {wanted:.4g} {reading.unit}")
        if deviations:
            metrics[f"{reading.name}_error_{reading.unit.lower()}"] = largest
    return metrics, findings


def _readings(transfer: Transfer, run: garage._Run) -> tuple[Reading, ...]:
    time, data, p = run.time, run.data, run.p
    declared = garage._parameters(transfer.design, _settings(transfer.axes), transfer.corner)
    load_a = transfer.axes["load_ma"] / 1e3 + declared["bridge_current"]
    buck_v = declared["reference"] * (1 + declared["r"]["R10"] / declared["r"]["R11"])
    usb_v = garage.GarageSettings().usb_voltage
    usb_load = 1 / (p["r"]["R22"] + p["r"]["R23"])
    before = [i for i, t in enumerate(time) if CARRIED_FROM_S <= t <= EVENT_S]
    last = [i for i, t in enumerate(time) if t >= time[-1] - (EVENT_S - CARRIED_FROM_S)]
    regulated = last if transfer.direction == "return" else before
    supplied = [i for i, t in enumerate(time) if t >= WATCH_FROM_S and data["v(3V3)"][i] >= PARTS["ESP32-MINI-1"]["supply_voltage"].min]
    return (
        Reading("accessory", "V", range(len(time)),
                [v - p["source_r"] * i for v, i in zip(data["v(ACC_IN)"], data["i(Vacc)"], strict=True)],
                [_accessory_v(transfer.axes, t) for t in time], SOURCE_TOLERANCE_V),
        Reading("usb", "V", before + last,
                [data["v(USB_5V)"][i] * (1 + p["usb_r"] * usb_load) + p["usb_r"] * data["i(Vldo)"][i] for i in before + last],
                [usb_v] * len(before + last), SOURCE_TOLERANCE_V),
        Reading("load", "A", supplied, [data["i(Vload)"][i] for i in supplied], [load_a] * len(supplied), LOAD_TOLERANCE * load_a),
        Reading("buck", "V", regulated, [data["v(BUCK_3V3)"][i] for i in regulated], [buck_v] * len(regulated),
                REGULATION_TOLERANCE * buck_v),
    )


def _accessory_v(axes: Mapping[str, matrix.AxisValue], moment: float) -> float:
    """State the declared source without the stimulus that the deck gets, so that each can expose the other."""
    volts, since = axes["input_v"], moment - EVENT_S
    if axes["direction"] == "return":
        return volts * min(max(since / garage._EDGE_S, 0.0), 1.0)
    fall_s = DECAY_S if axes["direction"] == "decay" else garage._EDGE_S
    return volts * min(moment / garage._EDGE_S, 1.0) * min(max(1 - since / fall_s, 0.0), 1.0)


def _supply(run: garage._Run) -> tuple[dict[str, float], list[str]]:
    """Require a valid rail, a valid EN and a running MCU from before the command to the end."""
    limits = PARTS["ESP32-MINI-1"]["supply_voltage"]
    watched = range(bisect_right(run.time, WATCH_FROM_S) - 1, len(run.time))
    rail, enable, running = (run.data[vector] for vector in ("v(3V3)", "v(EN)", "v(run)"))
    lowest, highest = min(watched, key=rail.__getitem__), max(range(len(rail)), key=rail.__getitem__)
    weakest = min(watched, key=lambda i: enable[i] / rail[i])
    ratio, stopped = enable[weakest] / rail[weakest], [i for i in watched if running[i] <= 0.5]
    findings = []
    if rail[lowest] < limits.min:
        findings.append(f"Supply continuity: 3V3 falls to {rail[lowest]:.3f} V at {run.time[lowest] * 1e3:.3f} ms,"
                        f" minimum {limits.min} V")
    indicated, near_s = _dip_indicator(run.time, rail, watched)
    if indicated < limits.min <= rail[lowest]:
        findings.append(f"Supply continuity: the slopes beside the samples near {near_s * 1e3:.3f} ms point to {indicated:.3f} V,"
                        f" minimum {limits.min} V")
    if rail[highest] > limits.max:
        findings.append(f"Supply continuity: 3V3 rises to {rail[highest]:.3f} V at {run.time[highest] * 1e3:.3f} ms,"
                        f" maximum {limits.max} V")
    if ratio < run.p["enable_high"]:
        findings.append(f"Supply continuity: EN is {ratio:.3f} x 3V3 at {run.time[weakest] * 1e3:.3f} ms,"
                        f" minimum {run.p['enable_high']} x")
    if stopped:
        findings.append(f"Supply continuity: MCU is not running at {run.time[stopped[0]] * 1e3:.3f} ms")
    return {
        "rail_min_v": rail[lowest], "rail_min_at_s": run.time[lowest], "rail_low_margin_v": rail[lowest] - limits.min,
        "rail_dip_indicator_v": min(indicated, rail[lowest]),
        "rail_max_v": rail[highest], "rail_max_at_s": run.time[highest], "rail_high_margin_v": limits.max - rail[highest],
        "enable_ratio_min": ratio,
    }, findings


def _dip_indicator(time: Sequence[float], values: Sequence[float], watched: range) -> tuple[float, float]:
    """Return the lowest point, with its time, where a falling and a rising slope beside two samples meet.

    It hints at a dip that the samples missed. It is no bound: between flat samples it sees nothing.
    """
    lowest = (math.inf, time[watched[0]])
    for i in watched[1:-2]:
        falling = (values[i] - values[i - 1]) / (time[i] - time[i - 1])
        rising = (values[i + 2] - values[i + 1]) / (time[i + 2] - time[i + 1])
        if falling < 0 < rising:
            step = time[i + 1] - time[i]
            meeting = min(max((values[i + 1] - values[i] - rising * step) / (falling - rising), 0.0), step)
            lowest = min(lowest, (values[i] + falling * meeting, time[i] + meeting))
    return lowest


def _command(run: garage._Run, change: Change | None) -> tuple[dict[str, float], list[str]]:
    """Compare the command with the change of source and with the timing of the contact model."""
    commands, closures = run.driven(CHANNEL), run.contact(CHANNEL)
    metrics, findings = {}, []
    if len(commands) == 1 and abs(commands[0][1] - commands[0][0] - COMMAND_WIDTH_S) > WIDTH_TOLERANCE_S:
        findings.append(f"Command width: the GPIO is high for {(commands[0][1] - commands[0][0]) * 1e3:.3f} ms,"
                        f" required {COMMAND_WIDTH_S * 1e3:g} ms within {WIDTH_TOLERANCE_S * 1e3:g} ms")
    if len(commands) == len(closures) == 1:
        [(on, off)], [(closed, opened)] = commands, closures
        close, release = _contact_delays(run.p)
        error = max(abs(closed - on - close), abs(opened - off - release))
        metrics = {"command_s": off - on, "contact_s": opened - closed, "contact_close_s": closed - on,
                   "contact_open_s": opened - off, "contact_timing_error_s": error}
        if error > CONTACT_TOLERANCE_S:
            findings.append(f"Contact timing: closed {(closed - on) * 1e3:.3f} ms after the GPIO and opened"
                            f" {(opened - off) * 1e3:.3f} ms after it, modelled {close * 1e3:.3f} and {release * 1e3:.3f} ms")
    if change:
        for name, spans in (("GPIO command", commands), ("contact closure", closures)):
            if not any(start < change.decided_s and change.taken_s < end for start, end in spans):
                findings.append(f"Command span: no {name} covers the source change from {change.decided_s * 1e3:.3f} to"
                                f" {change.taken_s * 1e3:.3f} ms")
        if metrics:
            metrics |= {"command_lead_s": change.decided_s - closed, "command_lag_s": opened - change.taken_s}
    return metrics, findings


def _contact_delays(p: dict) -> tuple[float, float]:
    """Solve the deck's contact model for the moments at which half the test load current flows."""
    conductance = 1 / (p["fixture_r"] + 2 * p["contact_r"]) - 1 / p["leak_r"]
    phase = 0.5 + math.atanh(2 * p["contact_r"] * conductance - 1) / 20
    return -p["turn_on"] * math.log2(1 - phase), -p["turn_off"] * math.log2(phase)


def _break(transfer: Transfer, run: garage._Run, change: Change | None) -> tuple[dict[str, float], list[str]]:
    """Find the declared delay in the samples, apart from any time that the new source waits for the rail to fall."""
    if change is None:
        return {}, []
    before, after = transfer.sources
    time, closes, opens = run.time, *_gate_times(transfer, run, change)
    coarsest = max(later - earlier for earlier, later in pairwise(time) if later > closes and earlier < opens)
    # The old path lets go somewhere between its last sample with current and the next one.
    release_error = max(0.0, time[change.held] - closes, closes - time[change.held + 1])
    takeover = change.taken_s - opens
    source, rail = run.data["v(USB_3V3)" if after == "USB" else "v(BUCK_3V3)"], run.data["v(3V3)"]
    waiting = [i for i in range(change.held, change.taken) if time[i] > opens + TIMING_TOLERANCE_S]
    able = [i for i in waiting if source[i] > rail[i] + run.p["feed_r"] * run.data["i(Vload)"][i]]
    findings = []
    if coarsest > transfer.switchover_s / 2:
        findings.append(f"Break before make: samples {coarsest * 1e6:.2f} µs apart are too far apart to show the declared"
                        f" {transfer.switchover_s * 1e6:.2f} µs")
    if change.gap_s < transfer.switchover_s:
        findings.append(f"Break before make: {after} took over {change.gap_s * 1e6:.2f} µs after {before},"
                        f" declared {transfer.switchover_s * 1e6:.2f} µs")
    if release_error > TIMING_TOLERANCE_S:
        findings.append(f"Break before make: {before} let go {release_error * 1e6:.2f} µs away from the declared"
                        f" delay of {transfer.switchover_s * 1e6:.2f} µs")
    if takeover < -TIMING_TOLERANCE_S:
        findings.append(f"Break before make: {after} took over {-takeover * 1e6:.2f} µs before the declared delay allows")
    if able:
        findings.append(f"Break before make: {after} could deliver at {time[able[0]] * 1e3:.4f} ms but took over"
                        f" at {change.taken_s * 1e3:.4f} ms")
    return {"break_step_s": coarsest, "release_error_s": release_error, "takeover_delay_s": max(takeover, 0.0),
            "source_gap_s": change.gap_s}, findings


def _gate_times(transfer: Transfer, run: garage._Run, change: Change) -> tuple[float, float]:
    """Predict from the selector's samples when the declared delay closes the old path and opens the new one.

    The deck delays its selector by one RC stage. The old path closes when 60 % of the change
    is left and the new one opens at 40 %, and the declared delay passes in between.
    """
    constant = transfer.switchover_s / math.log(0.6 / 0.4)
    left = [1 - v for v in run.data["v(sel)"]] if transfer.direction == "return" else run.data["v(sel)"]
    first = bisect_right(run.time, change.decided_s - 10 * garage._STATE_TAU_S) - 1
    level, moments = left[first], []
    for i in range(first + 1, len(left)):
        step, previous = run.time[i] - run.time[i - 1], level
        lag = (left[i] - left[i - 1]) / step * constant
        level = left[i] - lag + (previous - left[i - 1] + lag) * math.exp(-step / constant)
        while len(moments) < 2 and level <= (0.6, 0.4)[len(moments)]:
            moments.append(run.time[i - 1] + step * (previous - (0.6, 0.4)[len(moments)]) / (previous - level))
        if len(moments) == 2:
            return moments[0], moments[1]
    return math.inf, math.inf


def _paths(transfer: Transfer, run: garage._Run, change: Change | None) -> tuple[dict[str, float], list[str]]:
    """Require the old source to carry the load until it is lost or left, and the new one after settling."""
    before, after = (_SOURCES[source] for source in transfer.sources)
    decided = change.decided_s if change else EVENT_S
    # After an abrupt loss the rail storage helps the old path, so the two differ from the event on.
    carrying = [(before, CARRIED_FROM_S, EVENT_S if transfer.direction == "loss" else decided)]
    blocked = [(after, CARRIED_FROM_S, decided)]
    if change:
        carrying.append((after, decided + SETTLING_S, run.time[-1]))
        blocked.append((before, change.taken_s, run.time[-1]))
    findings = [f"Supply paths: {issue}" for window in carrying for issue in garage._handover_load_issues(run, *window)]
    blocked_peak = 0.0
    for path, start, end in blocked:
        peak = max(abs(value) for moment, value in zip(run.time, run.data[path], strict=True) if start <= moment <= end)
        blocked_peak = max(blocked_peak, peak)
        if peak >= garage._MUX_LEAK_A:
            findings.append(f"Supply paths: {path} carries {peak * 1e3:.3f} mA between {start * 1e3:.3f} and"
                            f" {end * 1e3:.3f} ms, limit {garage._MUX_LEAK_A * 1e3:g} mA")
    watched = [i for i, t in enumerate(run.time) if t >= WATCH_FROM_S]
    metrics = {"blocked_path_a": blocked_peak, "path_peak_a": max(max(map(abs, run.data[path])) for path in _SOURCES.values()),
               "reverse_path_a": max(0.0, *(-run.data[path][i] for path in _SOURCES.values() for i in watched)),
               "idle_led_a": max(run.peak(f"i(Vled_{name})") for name in garage._CHANNELS if name != CHANNEL)}
    if change:
        metrics |= {"change_delay_s": change.decided_s - EVENT_S,
                    "accessory_at_change_v": garage._at(run.time, run.data["v(ACC_PROTECTED)"], change.decided_s)}
    return metrics, findings


def _lab_findings(transfer: Transfer, run: garage._Run) -> list[str]:
    """Reuse the Lab's acceptance; its handover check covers a loss of the accessory supply only."""
    checks = garage._checks([run], transfer.settings, pulses())
    return [f"{check['name']}: {check['detail']}" for check in checks if check["status"] != "pass"
            and not (transfer.direction == "return" and check["name"] == "Source handover")]


def _executed_deck_sha256(transfer: Transfer, method: str) -> str:
    """Digest the deck as the Lab hands it to the solver for this integration method."""
    return hashlib.sha256(deck(transfer).replace(garage._INTEGRATION[0], method).encode()).hexdigest()


def _waveform_sha256(data: Mapping[str, list[float]]) -> str:
    waveform = hashlib.sha256()
    for name in sorted(data):
        waveform.update(name.encode() + b"\0" + array("d", data[name]).tobytes())
    return waveform.hexdigest()


if __name__ == "__main__":
    raise SystemExit(GATE.main())
