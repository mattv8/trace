"""CI gate: a garage door command survives every change between accessory and USB supply.

Each case solves the built-in garage deck once and judges the solver's own
samples by the Lab checks plus the checks below. See docs/transfer-gate.md.
"""

import hashlib
import math
import time
from array import array
from bisect import bisect_right
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import pairwise

from . import lab_garage as garage
from .cli import example
from .evidence import digest
from .lab_garage_parts import ASSUMPTIONS, PARTS
from .lab_rmt import pulses
from .sim import matrix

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
CONTACT_TOLERANCE_S = 10 * garage._STATE_TAU_S
SWITCHOVER_FACTOR = {"typical": 1, "doubled": 2}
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
    "blocked_path_a": "max", "path_peak_a": "max", "idle_led_a": "max", "largest_step_s": "max",
}


@dataclass(frozen=True)
class Transfer:
    """A garage deck in which the supply changes, and the change that is required of it."""

    direction: str
    corner: str
    switchover_s: float
    settings: dict
    parameters: dict
    stimulus: dict
    stop_s: float

    @property
    def sources(self) -> tuple[str, str]:
        """Name the source before and after the required change."""
        return ("USB", "buck") if self.direction == "return" else ("buck", "USB")


@dataclass(frozen=True)
class Change:
    """When the selector decided and when the new source first carried current."""

    decided_s: float
    taken_s: float
    gap_s: float


def set_up(axes: Mapping[str, matrix.AxisValue], design: dict | None = None) -> Transfer:
    """Set up one case of the matrix, on the example board unless another design is given."""
    volts = axes["input_v"]
    settings = garage.GarageSettings(scenario="handover_command", voltage=volts, load_ma=axes["load_ma"]).model_dump()
    stop = garage._duration(settings["scenario"], CHANNEL, pulses())
    parameters = garage._parameters(design or example("garage-controller"), settings, axes["corner"])
    parameters["mux_switchover"] *= SWITCHOVER_FACTOR[axes["switchover"]]
    stimulus = garage._stimulus(settings, pulses(), stop)
    if axes["direction"] == "decay":
        stimulus["accessory"] = [(0.0, 0.0), (garage._EDGE_S, volts), (EVENT_S, volts), (EVENT_S + DECAY_S, 0.0),
                                 (stop + 1, 0.0)]
    elif axes["direction"] == "return":
        stimulus["accessory"] = [(0.0, 0.0), (EVENT_S, 0.0), (EVENT_S + garage._EDGE_S, volts), (stop + 1, volts)]
    return Transfer(axes["direction"], axes["corner"], parameters["mux_switchover"], settings, parameters, stimulus, stop)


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
        _coverage(transfer, run), _supply(run), _command(run, change), _paths(transfer, run, change),
    ):
        metrics |= measured
        findings += broken
    return metrics, findings + _lab_findings(transfer, run)


def assess(transfer: Transfer) -> matrix.Outcome:
    run = solve(transfer)
    metrics, findings = judge(transfer, run)
    return metrics, findings, {
        "solver": run.data.version, "method": run.data.method,
        "retried": "no" if run.data.method == garage._INTEGRATION[0] else f"yes, after {garage._INTEGRATION[0]} failed",
        "deck_sha256": hashlib.sha256(deck(transfer).encode()).hexdigest(), "waveform_sha256": _waveform_sha256(run.data),
    }


def evaluate(case: matrix.Case) -> matrix.Outcome:
    return assess(set_up(case.axes))


def identity() -> dict[str, str]:
    return {"scope": SCOPE, "design_sha256": digest(example("garage-controller")),
            "command_sha256": garage.capture_identity()["sha256"]}


GATE = matrix.Gate(title="Garage supply transfer", cases=CASES, evaluate=evaluate, timeout_s=garage._BUDGET_S,
                   worst_is=WORST_IS, identity=identity)


def _observe_change(transfer: Transfer, run: garage._Run) -> tuple[Change | None, list[str]]:
    """Find the one required change of source, or say what happened instead."""
    before, after = transfer.sources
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
    # Between solver samples the crossing is unknown, so this is the longest gap the samples allow.
    gap = run.time[first_new] - run.time[last_old]
    findings = [] if gap >= transfer.switchover_s else [
        f"Break before make: {after} took over {gap * 1e6:.2f} µs after {before}, declared {transfer.switchover_s * 1e6:.2f} µs"]
    return Change(decided, run.time[first_new], gap), findings


def _coverage(transfer: Transfer, run: garage._Run) -> tuple[dict[str, float], list[str]]:
    largest, start = max((later - earlier, earlier) for earlier, later in pairwise(run.time))
    findings = []
    if largest > 1.01 * LARGEST_STEP_S:
        findings.append(f"Sample coverage: nothing for {largest * 1e3:.3f} ms after {start * 1e3:.3f} ms")
    if run.time[0] > LARGEST_STEP_S or not math.isclose(run.time[-1], transfer.stop_s, rel_tol=1e-6):
        findings.append(f"Sample coverage: {run.time[0]:g} to {run.time[-1]:g} s instead of 0 to {transfer.stop_s:g} s")
    return {"largest_step_s": largest}, findings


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
        "rail_max_v": rail[highest], "rail_max_at_s": run.time[highest], "rail_high_margin_v": limits.max - rail[highest],
        "enable_ratio_min": ratio,
    }, findings


def _command(run: garage._Run, change: Change | None) -> tuple[dict[str, float], list[str]]:
    """Compare the command with the change of source and with the timing of the contact model."""
    commands, closures = run.driven(CHANNEL), run.contact(CHANNEL)
    metrics, findings = {}, []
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
    metrics = {"blocked_path_a": blocked_peak, "path_peak_a": max(max(map(abs, run.data[path])) for path in _SOURCES.values()),
               "idle_led_a": max(run.peak(f"i(Vled_{name})") for name in garage._CHANNELS if name != CHANNEL)}
    if change:
        metrics |= {"change_delay_s": change.decided_s - EVENT_S, "source_gap_s": change.gap_s,
                    "accessory_at_change_v": garage._at(run.time, run.data["v(ACC_PROTECTED)"], change.decided_s)}
    return metrics, findings


def _lab_findings(transfer: Transfer, run: garage._Run) -> list[str]:
    """Reuse the Lab's acceptance; its handover check covers a loss of the accessory supply only."""
    checks = garage._checks([run], transfer.settings, pulses())
    return [f"{check['name']}: {check['detail']}" for check in checks if check["status"] != "pass"
            and not (transfer.direction == "return" and check["name"] == "Source handover")]


def _waveform_sha256(data: Mapping[str, list[float]]) -> str:
    waveform = hashlib.sha256()
    for name in sorted(data):
        waveform.update(name.encode() + b"\0" + array("d", data[name]).tobytes())
    return waveform.hexdigest()


if __name__ == "__main__":
    raise SystemExit(GATE.main())
