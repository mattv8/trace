"""The 108-case supply transfer gate: real cases, an independent solver and circuits it must reject."""

import json
import math
import shutil
import subprocess
import sys
from dataclasses import replace
from itertools import pairwise
from pathlib import Path

import pytest

from tracecad import garage_transfer as gate
from tracecad import lab_garage as garage
from tracecad.cli import example
from tracecad.lab_garage_parts import ASSUMPTIONS, PARTS
from tracecad.lab_rmt import pulses
from tracecad.sim.matrix import Case, MatrixReport, Unavailable, run_matrix

requires_ngspice = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
ROOT = Path(__file__).resolve().parents[1]
WEAKEST = {"direction": "loss", "input_v": 12, "load_ma": 500, "corner": "low", "switchover": "typical"}
USUAL = {"direction": "loss", "input_v": 20, "load_ma": 100, "corner": "nominal", "switchover": "typical"}
# Twice the largest change that finer time steps made to any of the 108 minima (docs/transfer-gate.md).
RAIL_TOLERANCE_V = 5e-4


def checks_of(findings):
    return {finding.partition(":")[0] for finding in findings}


# What is being solved

def test_the_gate_declares_every_combination_of_the_study():
    assert len(gate.CASES) == 108
    values = {axis: {case.axes[axis] for case in gate.CASES} for axis in gate.CASES[0].axes}
    assert values == {"direction": {"loss", "decay", "return"}, "input_v": {12, 20, 30}, "load_ma": {100, 500},
                      "corner": {"nominal", "low", "high"}, "switchover": {"typical", "doubled"}}


@pytest.mark.parametrize("corner", garage.CORNERS)
def test_an_abrupt_loss_solves_the_unchanged_lab_deck(corner):
    transfer = gate.set_up({**WEAKEST, "corner": corner})
    settings = garage.GarageSettings(scenario="handover_command", voltage=12, load_ma=500).model_dump()
    assert (gate.deck(transfer), transfer.stop_s) == garage.netlist(example("garage-controller"), settings, pulses(), corner)


@pytest.mark.parametrize(("change", "element"), [
    ({"switchover": "doubled"}, "Cseld"), ({"direction": "decay"}, "Vacc"), ({"direction": "return"}, "Vacc"),
])
def test_an_axis_changes_only_its_own_element(change, element):
    before, after = (gate.deck(gate.set_up({**WEAKEST, **axes})).splitlines() for axes in ({}, change))
    assert len(before) == len(after)
    assert [new.split()[0] for old, new in zip(before, after, strict=True) if old != new] == [element]


def test_the_change_windows_follow_the_datasheet_limits():
    # U7 releases after 12 to 28 ms, and the buck starts within 6 ms.
    assert gate.CHANGE_WINDOW_S["return"] == pytest.approx((0.012, 0.035))
    assert gate.CHANGE_WINDOW_S["decay"] == (0.0, 0.15)
    lightest_load_w = 3.3 * (0.1 + PARTS["CP2102N"]["supply_current"].typ) / ASSUMPTIONS["buck_efficiency"].nominal
    longest_hold_up_s = (4.7e-6 + 220e-9) * 30**2 / 2 / lightest_load_w
    assert longest_hold_up_s < gate.CHANGE_WINDOW_S["loss"][1] < 2.1 * longest_hold_up_s


def test_the_report_denies_any_manufacturing_meaning():
    identity = gate.GATE.identity()
    assert "no manufacturing approval" in identity["scope"]
    assert len(identity["design_sha256"]) == len(identity["command_sha256"]) == 64


# Representative cases on the real solver: the weakest rail of each direction, the latest and earliest
# source changes, the highest rail and the shortest contact closure.

REPRESENTATIVE = [
    WEAKEST, {**WEAKEST, "switchover": "doubled"},
    {**WEAKEST, "direction": "decay", "input_v": 30, "switchover": "doubled"},
    {**WEAKEST, "direction": "return", "switchover": "doubled"},
    {"direction": "return", "input_v": 30, "load_ma": 100, "corner": "high", "switchover": "typical"},
    {"direction": "loss", "input_v": 30, "load_ma": 100, "corner": "high", "switchover": "typical"},
]


@pytest.fixture(scope="module")
def representative():
    declared = {json.dumps(case.axes, sort_keys=True): case for case in gate.CASES}
    cases = [declared[json.dumps(axes, sort_keys=True)] for axes in REPRESENTATIVE]
    return run_matrix(cases, gate.evaluate, workers=2, timeout_s=gate.GATE.timeout_s, worst_is=gate.GATE.worst_is)


@requires_ngspice
def test_representative_transfers_pass_and_repeat_the_study(representative):
    assert representative.passed, representative.problems
    by_axes = [result.metrics for result in representative.results]
    assert by_axes[0]["rail_min_v"] == pytest.approx(3.08830595, abs=RAIL_TOLERANCE_V)
    assert by_axes[1]["rail_min_v"] == pytest.approx(3.04408096, abs=RAIL_TOLERANCE_V)
    assert by_axes[4]["rail_max_v"] == pytest.approx(3.49986597, abs=RAIL_TOLERANCE_V)
    assert representative.worst["rail_min_v"].case == representative.results[1].case.id
    for metrics in by_axes:
        assert 0.2491 < metrics["contact_s"] < 0.2499
        assert metrics["command_lead_s"] > 0.05 and metrics["command_lag_s"] > 0.02
    for result in representative.results:
        assert result.provenance["method"] in garage._INTEGRATION
        assert len(result.provenance["deck_sha256"]) == len(result.provenance["waveform_sha256"]) == 64


@requires_ngspice
def test_a_repeated_case_reproduces_its_waveform_exactly(representative):
    first = representative.results[3]
    _, _, provenance = gate.evaluate(first.case)
    assert provenance["waveform_sha256"] == first.provenance["waveform_sha256"]
    assert provenance["deck_sha256"] == first.provenance["deck_sha256"]


# An independent solution of the critical interval

def change_over(p, run, decided_s):
    """Integrate mux, storage and USB regulator by fixed-step Runge-Kutta, without ngspice.

    The inductor current and the instant of the selection are inputs. Everything
    from the mux to the MCU rail is solved again. Return the lowest rail voltage
    and its time.
    """
    step, start, end = 2e-8, gate.EVENT_S - 1e-6, decided_s + 8e-5
    tau, rc = garage._STATE_TAU_S, p["mux_switchover"] / math.log(1.5)
    flipped = decided_s - tau * math.log(2)
    supplied = [(t, i) for t, i in zip(run.time, run.data["i(Vl1)"], strict=True) if start - 1e-3 < t < end + 1e-3]
    segment = 0

    def inductor(t):
        nonlocal segment
        while supplied[segment + 1][0] < t:
            segment += 1
        (t0, i0), (t1, i1) = supplied[segment:segment + 2]
        return i0 + (i1 - i0) * (t - t0) / (t1 - t0)

    def selected(t):
        since = max(t - flipped, 0.0)
        return (rc * math.exp(-since / rc) - tau * math.exp(-since / tau)) / (rc - tau)

    def initial(vector):
        return garage._at(run.time, run.data[vector], start)

    led, demand = initial("i(Vled_door)"), p["load"] + p["bridge_current"]
    bleed = 1 / 1e5 + 1 / p["r"]["R4"]  # The deck's bleeder and the pull-down of the driven GPIO.

    def slope(t, state, inductor_a):
        buck_c, mux, bank, rail, usb, bus = state
        gate_v = selected(t)
        on = [min(max(2.5 * opening, 0.0), 1.0) / p["mux_r"] for opening in (gate_v - 0.6, 0.4 - gate_v)]

        def through(source, conductance):
            return conductance * (source - mux) * 0.5 * (1 + math.tanh((source - mux + p["mux_blocking"]) / 5e-3))

        buck_a = through(buck_c + 5e-3 * inductor_a, on[0])
        buck_a = through(buck_c + 5e-3 * (inductor_a - buck_a), on[0])
        usb_a = through(usb, on[1])
        regulator_a = min(max(50 * (p["ldo_v"] - usb), 0.0), p["ldo_limit"], max(bus - usb, 0.0) / p["ldo_r"])
        feed_a = (mux - rail) / p["feed_r"]
        load_a = demand * 0.5 * (1 + math.tanh((rail - 1.8) / 0.2)) + rail * bleed + led
        return ((inductor_a - buck_a) / p["output_c"], (buck_a + usb_a - (mux - bank) / 0.03 - feed_a) / p["mux_c"],
                (mux - bank) / 0.03 / p["bank_c"], (feed_a - load_a) / p["rail_c"], (regulator_a - usb_a) / p["ldo_c"],
                ((5.0 - bus) / p["usb_r"] - regulator_a) / p["usb_c"])

    rail = initial("v(3V3)")
    mux = rail + p["feed_r"] * (demand + led + rail * bleed)
    state = (initial("v(BUCK_3V3)"), mux, mux, rail, initial("v(USB_3V3)"), initial("v(USB_5V)"))
    lowest = (rail, start)
    for index in range(round((end - start) / step)):
        t = start + index * step
        currents = inductor(t), inductor(t + step / 2), inductor(t + step)
        first = slope(t, state, currents[0])
        second = slope(t + step / 2, tuple(x + step / 2 * k for x, k in zip(state, first, strict=True)), currents[1])
        third = slope(t + step / 2, tuple(x + step / 2 * k for x, k in zip(state, second, strict=True)), currents[1])
        fourth = slope(t + step, tuple(x + step * k for x, k in zip(state, third, strict=True)), currents[2])
        state = tuple(x + step / 6 * (a + 2 * b + 2 * c + d)
                      for x, a, b, c, d in zip(state, first, second, third, fourth, strict=True))
        lowest = min(lowest, (state[3], t + step))
    return lowest


def solve_twice(case):
    """Solve a case with ngspice and its critical interval again with the independent solver."""
    transfer = gate.set_up(case.axes)
    run = gate.solve(transfer)
    metrics, findings = gate.judge(transfer, run)
    lowest_v, at_s = change_over(transfer.parameters, run, gate.EVENT_S + metrics["change_delay_s"])
    return {**metrics, "reference_v": lowest_v, "reference_at_s": at_s}, findings, {"solver": run.data.version}


@requires_ngspice
def test_the_weakest_rail_agrees_with_an_independent_solver():
    cases = [Case(f"{volts} V, {switchover}", {**WEAKEST, "input_v": volts, "switchover": switchover})
             for volts, switchover in ((12, "typical"), (12, "doubled"), (30, "doubled"))]
    report = run_matrix(cases, solve_twice, workers=3, timeout_s=gate.GATE.timeout_s)
    assert report.passed, report.problems
    for result in report.results:
        assert result.metrics["rail_min_v"] == pytest.approx(result.metrics["reference_v"], abs=RAIL_TOLERANCE_V)
        assert result.metrics["rail_min_at_s"] == pytest.approx(result.metrics["reference_at_s"], abs=1e-6)


FINE_STEP_S = 2.5e-7


def solve_finely(case):
    """Force a solver time point every 250 ns around the change of source that the coarse run found."""
    transfer, centre = gate.set_up(case.axes), case.axes["centre_s"]
    corners = " ".join(f"{centre + index * FINE_STEP_S:.12g} {index % 2}" for index in range(-200, 481))
    comb = f"Vcomb comb 0 PWL(0 0 {corners})\nRcomb comb 0 1k\n"
    data = garage.solve(gate.deck(transfer).replace(".model dled", comb + ".model dled", 1), transfer.stop_s)
    run = garage._Run(transfer.corner, data, transfer.parameters)
    metrics, findings = gate.judge(transfer, run)
    near = max(b - a for a, b in pairwise(run.time) if centre - 4e-5 < a < centre + 1e-4)
    return {**metrics, "step_near_change_s": near}, findings, {"solver": data.version}


@requires_ngspice
def test_finer_time_steps_do_not_move_the_weakest_rail(representative):
    coarse = {result.case.axes["direction"]: result for result in representative.results[1:4]}
    assert set(coarse) == set(gate.CHANGE_WINDOW_S)
    cases = [Case(direction, {**result.case.axes, "centre_s": gate.EVENT_S + result.metrics["change_delay_s"]})
             for direction, result in coarse.items()]
    fine = run_matrix(cases, solve_finely, workers=3, timeout_s=gate.GATE.timeout_s)
    assert fine.passed, fine.problems
    for result in fine.results:
        assert result.metrics["step_near_change_s"] < 1.05 * FINE_STEP_S
        assert result.metrics["rail_min_v"] == pytest.approx(coarse[result.case.id].metrics["rail_min_v"], abs=RAIL_TOLERANCE_V)


# Circuits, stimuli and expectations that the gate must reject, each for its own reason

INTERRUPTED = {"Supply continuity", "Handover continuity", "Command pulse width"}
# After a short dip the rail is valid again before the supervisor has pulled EN low.
DIPPED = {*INTERRUPTED, "Reset sequencing"}
SLOWDOWN = 20


def with_parameters(transfer, **changes):
    return replace(transfer, parameters={**transfer.parameters, **changes})


def with_stimulus(axes, **changes):
    transfer = gate.set_up(axes)
    stimulus = {name: garage._drive_points(intervals, transfer.stop_s) for name, intervals in changes.items()}
    return replace(transfer, stimulus={**transfer.stimulus, **stimulus})


def without_bank():
    transfer = gate.set_up({**WEAKEST, "switchover": "doubled"})
    return replace(transfer, parameters={name: value for name, value in transfer.parameters.items() if name != "bank_c"})


def with_a_fifth_of_the_storage():
    transfer = gate.set_up(WEAKEST)
    return with_parameters(transfer, **{name: 0.2 * transfer.parameters[name] for name in ("bank_c", "rail_c")})


def with_a_slow_mux(direction):
    transfer = gate.set_up({**WEAKEST, "direction": direction})
    slowed = SLOWDOWN * transfer.switchover_s
    return replace(with_parameters(transfer, mux_switchover=slowed), switchover_s=slowed)


def with_the_doubled_delay_ignored():
    transfer = gate.set_up({**WEAKEST, "switchover": "doubled"})
    return with_parameters(transfer, mux_switchover=transfer.switchover_s / 2)


# Control: (how to build it, checks that must fail, further checks that may fail with them)
CONTROLS = {
    "no storage bank": (without_bank, DIPPED, set()),
    "a fifth of the storage": (with_a_fifth_of_the_storage, DIPPED, set()),
    "slow mux on loss": (lambda: with_a_slow_mux("loss"), INTERRUPTED, {"Command span"}),
    "slow mux on return": (lambda: with_a_slow_mux("return"), INTERRUPTED, {"Command span"}),
    "no USB": (lambda: with_stimulus(WEAKEST, usb=[]),
               {*INTERRUPTED, "Supply paths", "Source handover", "Supply rail"}, set()),
    "command ends before the change": (lambda: with_stimulus(USUAL, door=[(0.34, 0.59)]), {"Command span", "Inactive outputs"}, set()),
    "command starts after the change": (lambda: with_stimulus(USUAL, door=[(0.9, 1.15)]), {"Command span", "Inactive outputs"}, set()),
    "second pulse": (lambda: with_stimulus(USUAL, door=[(0.5, 0.75), (0.85, 0.95)]), {"Command pulse width", "Inactive outputs"}, set()),
    # At 100 mA the current of the second LED also exceeds the tolerance between path and load.
    "second output": (lambda: with_stimulus(USUAL, light=[(0.55, 0.65)]), {"Inactive outputs"}, {"Supply paths", "Source handover"}),
    "loss instead of return": (lambda: replace(gate.set_up(USUAL), direction="return"), {"Source change", "Supply paths"}, set()),
    "return instead of loss": (lambda: replace(gate.set_up({**USUAL, "direction": "return"}), direction="loss"),
                               {"Source change", "Supply paths", "Source handover"}, set()),
    "dead time not doubled": (with_the_doubled_delay_ignored, {"Break before make"}, set()),
}


def assess_control(case):
    build, _, _ = CONTROLS[case.id]
    return gate.assess(build())


@pytest.fixture(scope="module")
def controls():
    report = run_matrix([Case(name, {}) for name in CONTROLS], assess_control, workers=3, timeout_s=gate.GATE.timeout_s)
    return {result.case.id: result for result in report.results}


@requires_ngspice
@pytest.mark.parametrize("name", CONTROLS)
def test_the_gate_rejects_each_control_for_its_own_reason(controls, name):
    _, required, possible = CONTROLS[name]
    assert controls[name].status == "fail"
    assert required <= checks_of(controls[name].findings) <= required | possible, controls[name].findings


@requires_ngspice
def test_controls_fail_by_the_amount_that_their_defect_explains(controls):
    supervisor_v = gate.set_up(WEAKEST).parameters["supervisor_v"]
    for name in ("no storage bank", "a fifth of the storage"):
        assert 2.8 < controls[name].metrics["rail_min_v"] < supervisor_v
    for name in ("slow mux on loss", "slow mux on return"):
        assert controls[name].metrics["source_gap_s"] > SLOWDOWN * 6.2e-6
        assert controls[name].metrics["rail_min_v"] < 2.6
    assert controls["dead time not doubled"].metrics["source_gap_s"] < 2 * 6.2e-6
    for name, reason in {"no USB": "USB never carried the load", "second output": "light contact closed",
                         "second pulse": "2 GPIO pulses and 2 contact closures",
                         "loss instead of return": "saw to USB at", "return instead of loss": "saw to buck at"}.items():
        assert any(reason in finding for finding in controls[name].findings), controls[name].findings


@requires_ngspice
def test_the_original_circuit_collapses_and_cuts_the_command(original_garage):
    metrics, findings, _ = gate.assess(gate.set_up(USUAL, original_garage))
    assert metrics["rail_min_v"] == pytest.approx(1.4, abs=0.1)
    assert metrics["contact_s"] == pytest.approx(0.101, abs=1e-3)
    assert checks_of(findings) == {*INTERRUPTED, "Command span"}
    assert any("contact closed 101" in finding for finding in findings)


# One defect at a time in an otherwise good waveform

@pytest.fixture(scope="module")
def good():
    if not shutil.which("ngspice"):
        pytest.skip("requires ngspice")
    transfer = gate.set_up(USUAL)
    run = gate.solve(transfer)
    assert not gate.judge(transfer, run)[1]
    return transfer, run


def tampered(run, vector, window, change):
    start, end = window
    data = dict(run.data)
    data[vector] = [change(value) if start <= t <= end else value
                    for t, value in zip(run.time, run.data[vector], strict=True)]
    return garage._Run(run.corner, data, run.p)


def thinned(run, keep):
    data = {name: [value for t, value in zip(run.time, values, strict=True) if keep(t)] for name, values in run.data.items()}
    return garage._Run(run.corner, data, run.p)


@pytest.mark.parametrize(("vector", "window", "change", "expected"), [
    ("v(3V3)", (0.47, 0.471), lambda v: 2.99, {"Supply continuity", "Reset sequencing"}),
    ("v(3V3)", (0.9, 0.901), lambda v: 3.61, {"Supply continuity", "Supply rail", "Handover continuity"}),
    ("v(EN)", (0.47, 0.471), lambda v: 0.7 * v, {"Supply continuity"}),
    ("v(run)", (0.47, 0.4705), lambda v: 0.0, {"Supply continuity"}),
    ("v(sel)", (0.7, 0.701), lambda v: 1.0, {"Source change", "Source handover"}),
    ("v(sel)", (0.6, 0.613), lambda v: 1.0, {"Source change"}),
    ("v(sel)", (0.0, 1.25), lambda v: 1.0 - v, {"Source change", "Source handover"}),
    ("i(Vmux1)", (0.9, 0.901), lambda v: 2e-3, {"Supply paths"}),
    ("i(Vmux1)", (0.58, 0.581), lambda v: 0.5 * v, {"Supply paths", "Source handover"}),
    ("i(Vmux2)", (0.9, 0.901), lambda v: 0.8 * v, {"Supply paths"}),
    ("i(Vmux2)", (0.58, 0.581), lambda v: 2e-3, {"Supply paths", "Source handover"}),
    ("i(Vloop_door)", (0.75, 0.7512), lambda v: 0.01, {"Contact timing"}),
    ("i(Vloop_door)", (0.6, 0.603), lambda v: 0.0, {"Command span", "Command pulse width"}),
    ("i(Vled_lock)", (0.8, 0.801), lambda v: 0.5e-3, {"Inactive outputs"}),
    ("i(Vl1)", (0.3, 0.301), lambda v: 2.5, {"Component stress"}),
    ("i(Vldo)", (0.3, 0.301), lambda v: 0.601, {"Component stress"}),
], ids=["dip-before-event", "overshoot", "enable", "reset", "bounce", "late", "wrong-way", "old-path-returns", "old-path-weak",
        "new-path-weak", "new-path-early", "contact-held", "contact-opens", "idle-led", "inductor", "regulator"])
def test_each_defect_is_found_on_its_own(good, vector, window, change, expected):
    transfer, run = good
    _, findings = gate.judge(transfer, tampered(run, vector, window, change))
    assert checks_of(findings) == expected, findings


@requires_ngspice
def test_the_old_source_must_carry_the_load_until_the_change_itself():
    transfer = gate.set_up({**USUAL, "direction": "return"})
    run = gate.solve(transfer)
    assert not gate.judge(transfer, run)[1]
    _, findings = gate.judge(transfer, tampered(run, "i(Vmux2)", (0.612, 0.613), lambda v: 0.5 * v))
    assert checks_of(findings) == {"Supply paths"}


def test_the_old_path_must_stay_blocked_from_the_takeover_on(good):
    transfer, run = good
    metrics, _ = gate.judge(transfer, run)
    taken_s = gate.EVENT_S + metrics["change_delay_s"] + metrics["source_gap_s"]
    returning = tampered(run, "i(Vmux1)", (taken_s + 1e-3, taken_s + 2e-3), lambda v: 5e-3)
    assert checks_of(gate.judge(transfer, returning)[1]) == {"Supply paths"}


def test_an_old_path_that_never_conducted_is_named(good):
    transfer, run = good
    _, findings = gate.judge(transfer, tampered(run, "i(Vmux1)", (0.0, 1.25), lambda v: 0.0))
    assert checks_of(findings) == {"Supply paths", "Source handover"}


def test_solver_error_at_the_clamp_of_the_regulator_is_not_an_overload(good):
    """The deck clamps the LDO at its acceptance limit; ngspice 45.2 returned 7.3e-6 more."""
    transfer, run = good
    _, findings = gate.judge(transfer, tampered(run, "i(Vldo)", (0.3, 0.301), lambda v: 0.600004351))
    assert not findings


def test_missing_samples_are_found(good):
    transfer, run = good
    _, gap = gate.judge(transfer, thinned(run, lambda t: not 0.8 < t < 0.802))
    assert checks_of(gap) == {"Sample coverage"}
    _, cut = gate.judge(transfer, thinned(run, lambda t: t < 1.2))
    assert "Sample coverage" in checks_of(cut)


# Runs without usable evidence

def test_a_missing_solver_is_unavailable(monkeypatch):
    monkeypatch.setattr(garage.shutil, "which", lambda _: None)
    with pytest.raises(Unavailable, match="not installed"):
        gate.evaluate(gate.CASES[0])


def test_a_stalled_solver_is_a_timeout_under_the_unchanged_lab_limits(monkeypatch, tmp_path):
    assert (garage._TIMEOUT_S, garage._BUDGET_S) == (12, 40)
    stalled = tmp_path / "ngspice"
    stalled.write_text("#!/bin/sh\nexec sleep 60\n")
    stalled.chmod(0o755)
    monkeypatch.setattr(garage.shutil, "which", lambda _: str(stalled))
    monkeypatch.setattr(garage, "_TIMEOUT_S", 0.3)
    with pytest.raises(TimeoutError, match="0.3 s"):
        gate.evaluate(gate.CASES[0])


def test_a_solver_that_gives_up_early_is_unavailable(monkeypatch, tmp_path):
    aborted = tmp_path / "ngspice"
    aborted.write_text("#!/bin/sh\necho 'doAnalyses: TRAN:  Timestep too small'\n")
    aborted.chmod(0o755)
    monkeypatch.setattr(garage.shutil, "which", lambda _: str(aborted))
    with pytest.raises(Unavailable, match="did not complete"):
        gate.evaluate(gate.CASES[0])


def test_a_replaced_integration_method_is_recorded(monkeypatch, good):
    transfer, run = good

    def solve(deck, *_):
        if f"{garage._INTEGRATION[1]}\n" not in deck:
            raise garage.LabUnavailable("timestep too small")
        data = garage._Solution(run.data)
        data.version = run.data.version
        return data

    monkeypatch.setattr(garage, "solve", solve)
    _, findings, provenance = gate.assess(transfer)
    assert not findings
    assert provenance["method"] == garage._INTEGRATION[1]
    assert provenance["retried"].startswith("yes")


def test_a_solver_that_hides_its_version_is_unavailable(monkeypatch, good):
    _, run = good
    anonymous = garage._Solution(run.data)
    monkeypatch.setattr(garage, "solve", lambda *_: anonymous)
    with pytest.raises(Unavailable, match="version"):
        gate.evaluate(Case("usual", USUAL))


# The command that CI runs

@requires_ngspice
def test_a_shard_runs_from_the_command_line_but_is_not_the_gate(tmp_path):
    report = tmp_path / "part.json"
    command = [sys.executable, "-m", "tracecad.garage_transfer"]
    ran = subprocess.run([*command, "--workers", "2", "--shard", "3/54", "--out", report],
                         cwd=ROOT, capture_output=True, text=True, check=False)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    part = MatrixReport.from_json(report.read_text())
    assert part.status == "incomplete" and len(part.results) == 2 and len(part.declared) == 108
    merged = subprocess.run([*command, "--merge", report], cwd=ROOT, capture_output=True, text=True, check=False)
    assert merged.returncode == 1 and merged.stdout.count(": not run") == 106
