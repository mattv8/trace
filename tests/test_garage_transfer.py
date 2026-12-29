"""The 108-case supply transfer gate: real cases, an independent solver and circuits it must reject."""

import hashlib
import json
import math
import shutil
import subprocess
import sys
from bisect import bisect
from dataclasses import replace
from itertools import pairwise
from pathlib import Path

import pytest

from tracecad.circuits.garage import model as garage
from tracecad.circuits.garage import transfer as gate
from tracecad.circuits.garage.parts import ASSUMPTIONS, PARTS
from tracecad.circuits.garage.rmt import pulses
from tracecad.cli import example
from tracecad.sim.matrix import (
    Case,
    CaseResult,
    MatrixReport,
    Shard,
    Unavailable,
    matrix_identity,
    run_matrix,
)

requires_ngspice = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
ROOT = Path(__file__).resolve().parents[1]
WEAKEST = {"direction": "loss", "input_v": 12, "load_ma": 500, "corner": "low", "switchover": "typical"}
USUAL = {"direction": "loss", "input_v": 20, "load_ma": 100, "corner": "nominal", "switchover": "typical"}
# Finer time steps and a separate solution move the minima by up to 0.13 mV (examples/garage-controller/simulation/transfer-gate.md).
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


# Every value that the deck takes from a datasheet or an assumption, for the nominal, low and high corner
# or for all three. Worked out by hand from the limits in the cited sources, at 25 °C and 1 % resistors.
CORNER_VALUES = {
    # TI LMR36510 SNVSBD7B 6.5, 6.6 and 6.8; the reference multiplies 1 V ± 1.5 % with a regulation of -1.5 to +2.5 %.
    "uvlo_rise": (3.8, 4.0, 3.6), "uvlo_fall": (3.3, 3.5, 3.1), "reference": (1.0, 0.970225, 1.040375), "duty": 0.98,
    "soft_start": (4.5e-3, 6e-3, 3e-3), "current_limit": (2.0, 1.6, 2.4), "quiescent": (26e-6, 36e-6, 26e-6),
    # Averaged buck model, assumed; Bourns SRP7028A-220M: 22 µH ± 20 %, 165 mΩ, at most 190 mΩ.
    "efficiency": 0.8, "loop_r": 2.0, "kp": 6.9, "ki": 21.6e3,
    "inductance": (22e-6, 17.6e-6, 26.4e-6), "inductor_r": (0.165, 0.190, 0.165),
    # TI TPS2116 SLVSFG1A 6.3, 6.5 and 6.6; the hysteresis is assumed for the solver.
    "mux_r": (0.040, 0.059, 0.040), "mux_reference": (1.0, 1.08, 0.92), "mux_switchover": 6.2e-6, "mux_blocking": 0.042,
    "mux_soft_start": 1.3e-3, "mux_valid": 1.6, "mux_hysteresis": 0.004,
    # Diodes AP2112 DS39724 p. 8: 250 mV, at most 400 mV at 600 mA. USB cable assumed. Silicon Labs CP2102N 1.5 table 3.2.
    "ldo_v": (3.3, 3.251, 3.350), "ldo_r": (0.25 / 0.6, 0.4 / 0.6, 0.25 / 0.6), "ldo_limit": 0.6, "usb_r": 0.25,
    "bridge_current": (9.5e-3, 13.7e-3, 9.5e-3),
    # Murata bias curves at 3.3 V: 40 % of 220 µF and 53 % of 100 µF, both ± 20 %.
    "bank_c": (88e-6, 70.4e-6, 105.6e-6), "output_c": (141.07e-6, 112.85e-6, 169.3e-6), "rail_c": (91.43e-6, 72.85e-6, 110.5e-6),
    # Other ceramics are assumed at 70, 50 and 100 %, those at the input at 60, 40 and 100 %, C27 at ± 10 %.
    "mux_c": (0.7e-6, 0.5e-6, 1e-6), "usb_c": (0.7e-6, 0.5e-6, 1e-6), "ldo_c": (1.4e-6, 1e-6, 2e-6), "enable_c": (0.7e-6, 0.5e-6, 1e-6),
    "input_c": (2.952e-6, 1.968e-6, 4.92e-6), "feedforward_c": (8.2e-9, 7.38e-9, 9.02e-9),
    # Assumed accessory source; DC estimate of the routed feed, +25 % / -20 %; Littelfuse 466 series; Bourns SMAJ33A.
    "source_r": (0.1, 1.0, 0.02), "feed_r": (0.0906, 0.11325, 0.07248), "fuse_r": 0.106, "tvs_bv": 36.7, "tvs_r": 1.95,
    # TI TLV803E SLVSES2J 7.5 and 7.6, delay variant A; TI TPS3808G01 6.5 and 6.6; Nexperia PMZ290UNE.
    "supervisor_v": (2.93, 2.989, 2.871), "supervisor_hysteresis": (0.012, 0.015, 0.009), "supervisor_delay": (0.2, 0.27, 0.13),
    "supervisor_valid": 0.7, "supervisor_r": 150.0, "sense_threshold": (0.405, 0.3969, 0.4131), "sense_hysteresis": 0.015,
    "sense_release": (0.020, 0.028, 0.012), "sense_assert": 20e-6, "shunt_threshold": (0.75, 0.95, 0.5),
    # Espressif ESP32-MINI-1 v1.8 table 15, ESP-IDF v5.3 brown-out level 0; boot time and drive strength are assumed.
    "enable_low": 0.6, "enable_high": 0.75, "brownout": (2.43, 2.48, 2.38), "boot": 0.05, "gpio_r": (25.0, 33.0, 16.5),
    # Panasonic AQY212S ASCTB136E p. 2; the LED curve passes 1.14 V at 5 mA and 1.25 V, at most 1.5 V, at 50 mA. Assumed test load.
    "led_n": 1.84791865, "led_is": (2.16438064e-13, 1.15506485e-15, 2.16438064e-13), "led_on": (0.9e-3, 3e-3, 0.42e-3),
    "led_off": (0.85e-3, 0.85e-3, 0.399e-3), "contact_r": (0.83, 2.5, 0.83), "leak_r": 60e6,
    "turn_on": (0.65e-3, 2e-3, 0.65e-3), "turn_off": (0.08e-3, 0.2e-3, 0.08e-3), "fixture_v": 24.0, "fixture_r": 2400.0,
    # Yageo RC0402 1 % and RT0402 0.1 % (R10, R11), each to its weaker side.
    **dict.fromkeys(("R1", "R2", "R3"), (220, 222.2, 217.8)), **dict.fromkeys(("R4", "R5", "R6"), (10e3, 9.9e3, 10.1e3)),
    "R10": (100e3, 99.9e3, 100.1e3), "R11": (42.2e3, 42242.2, 42157.8), "R12": (100e3, 99e3, 101e3),
    "R13": (13.3e3, 13433, 13167), "R14": (56e3, 56560, 55440), "R15": (33e3, 33330, 32670),
}


@pytest.fixture(scope="module")
def corners():
    parameters = [gate.set_up({**WEAKEST, "corner": corner}).parameters for corner in ("nominal", "low", "high")]
    return [{**values, **values["r"]} for values in parameters]


@pytest.mark.parametrize("name", CORNER_VALUES)
def test_every_corner_uses_the_value_of_its_source(corners, name):
    sourced = CORNER_VALUES[name]
    assert [values[name] for values in corners] == pytest.approx(sourced if isinstance(sourced, tuple) else [sourced] * 3, rel=1e-6, abs=0)


def test_no_value_of_a_corner_lacks_a_source(corners):
    """The other values are the load of the case and the parts on the board, which no corner moves."""
    moved = {name for name in corners[0]["r"] if len({values[name] for values in corners}) > 1}
    assert corners[0].keys() - corners[0]["r"].keys() - {"r", "load"} | moved == CORNER_VALUES.keys()


# The decks of the weakest loss in each corner. All their numbers were compared with the values above on 2026-12-24:
# a list written by hand named the values that each line must hold, the nominal deck showed them there, and the low and
# high values in the same places gave the other two decks to the last character. If a digest changes, compare again.
# On 2026-12-26 R15 went from 51 to 33 kOhm: its line is the only one that changed in the three decks.
CORNER_DECKS = {
    "nominal": "d3f8499ea57d20b13ac59ab4cb57e525333b7ebcda71ada2d18ae538f2072f4d",
    "low": "4f3159b6389b96256ee3bf9c8386acaf5b2e206f2ff1548dac059bed2343f101",
    "high": "94fc92cd443f90db1ee9f078571759f97921a312a222a8b45b0787de7bc21cf4",
}


@pytest.mark.parametrize("corner", CORNER_DECKS)
def test_the_solver_gets_the_compared_deck_of_each_corner(corner):
    deck = gate.deck(gate.set_up({**WEAKEST, "corner": corner}))
    assert hashlib.sha256(deck.encode()).hexdigest() == CORNER_DECKS[corner]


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


# Reports that look complete but are not this gate's evidence

def parts_of(labels, result_of, **rules):
    """Split invented results into two reports, as if they were the parts named by the labels."""
    ruled = {"worst_is": gate.GATE.worst_is, "uniform": ("solver",), "recorded": gate.GATE.recorded,
             "expected": {case.id: gate.GATE.expected(case) for case in gate.CASES}, **rules}
    return [MatrixReport(declared=gate.CASES, results=tuple(map(result_of, Shard(index, 2).select(gate.CASES))), shard=label,
                         identity=matrix_identity(gate.evaluate, gate.identity()), **ruled)
            for index, label in enumerate(labels, 1)]


def merged(tmp_path, reports):
    paths = [tmp_path / f"{index}.json" for index in range(len(reports))]
    for path, report in zip(paths, reports, strict=True):
        path.write_text(report.to_json())
    try:
        return gate.GATE.main(["--merge", *map(str, paths)])
    except SystemExit as refused:
        return refused.code


HALVES = (Shard(1, 2), Shard(2, 2))


def test_a_merge_needs_the_evidence_of_this_gate(tmp_path, capsys):
    mislabelled = (Shard(2, 2), Shard(2, 2))

    def unrelated(case):
        return CaseResult(case, "pass", {"irrelevant": 1.0}, (), 0.0, {})

    lax = {"worst_is": {}, "uniform": (), "recorded": (), "expected": {}}
    assert merged(tmp_path, parts_of(mislabelled, unrelated, **lax)) == 2
    assert merged(tmp_path, parts_of(HALVES, unrelated, **lax)) == 2
    assert merged(tmp_path, parts_of(mislabelled, unrelated)) == 2
    capsys.readouterr()
    assert merged(tmp_path, parts_of(HALVES, unrelated)) == 1
    out = capsys.readouterr().out
    assert out.count(": rail_min_v was not measured") == 108
    for key in ("solver", "environment", "method", "retried", "deck_sha256", "waveform_sha256"):
        assert out.count(f": {key} was not recorded") == 108, key


def test_a_merge_needs_every_case_on_its_own_deck_and_one_solver_build(tmp_path, capsys):
    """A merge believes what consistent reports say, but they must be consistent."""
    def recorded(case, deck_of=None, build="the build"):
        provenance = dict.fromkeys(gate.GATE.recorded, "stated")
        deck, _ = gate.GATE.expected(deck_of or case)["deck_sha256"]
        return CaseResult(case, "pass", dict.fromkeys(gate.GATE.worst_is, 1.0), (), 0.0,
                          {**provenance, "deck_sha256": deck, "solver": f"ngspice-47 {build}"})

    def on_the_next_deck(case):
        return recorded(case, deck_of=gate.CASES[(gate.CASES.index(case) + 1) % len(gate.CASES)])

    def from_two_builds(case):
        return recorded(case, build=f"build {gate.CASES.index(case) % 2}")

    assert merged(tmp_path, parts_of(HALVES, recorded)) == 0
    assert merged(tmp_path, parts_of(HALVES, on_the_next_deck)) == 1
    assert capsys.readouterr().out.count(": deck_sha256 belongs to other inputs") == 108
    assert merged(tmp_path, parts_of(HALVES, from_two_builds)) == 2
    assert "solver differs between cases" in capsys.readouterr().err


def test_every_case_has_decks_of_its_own():
    digests = [digest for case in gate.CASES for digest in gate.GATE.expected(case)["deck_sha256"]]
    assert len(digests) == len(set(digests)) == 2 * len(gate.CASES)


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
    assert by_axes[0]["rail_min_v"] == pytest.approx(3.09131350, abs=RAIL_TOLERANCE_V)
    assert by_axes[1]["rail_min_v"] == pytest.approx(3.04705189, abs=RAIL_TOLERANCE_V)
    assert by_axes[4]["rail_max_v"] == pytest.approx(3.49986597, abs=RAIL_TOLERANCE_V)
    assert representative.worst["rail_min_v"].case == representative.results[1].case.id
    for metrics in by_axes:
        assert 0.2491 < metrics["contact_s"] < 0.2499
        assert metrics["command_lead_s"] > 0.05 and metrics["command_lag_s"] > 0.02
    for result in representative.results:
        assert result.provenance["method"] in garage._INTEGRATION
        assert result.provenance["deck_sha256"] in gate.GATE.expected(result.case)["deck_sha256"]
        version, build = result.provenance["solver"].split()
        assert version.startswith("ngspice-") and len(build) == len(result.provenance["waveform_sha256"]) == 64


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

INTERRUPTED = {"Supply continuity", "Handover continuity", "Command pulse width", "Command width"}
# After a short dip the rail is valid again before the supervisor has pulled EN low.
DIPPED = {*INTERRUPTED, "Reset sequencing"}
SLOWDOWN = 20


def with_parameters(transfer, **changes):
    return replace(transfer, parameters={**transfer.parameters, **changes})


def with_stimulus(axes, **changes):
    transfer = gate.set_up(axes)
    stimulus = {name: garage._drive_points(intervals, transfer.stop_s) for name, intervals in changes.items()}
    return replace(transfer, stimulus={**transfer.stimulus, **stimulus})


def mislabelled(axes, **claimed):
    """Solve one case, but let it count as another."""
    return replace(gate.set_up(axes), axes={**axes, **claimed})


def without_bank(switchover="doubled"):
    transfer = gate.set_up({**WEAKEST, "switchover": switchover})
    return replace(transfer, parameters={name: value for name, value in transfer.parameters.items() if name != "bank_c"})


def with_a_fifth_of_the_storage():
    transfer = gate.set_up(WEAKEST)
    return with_parameters(transfer, **{name: 0.2 * transfer.parameters[name] for name in ("bank_c", "rail_c")})


def with_a_slow_mux(direction):
    transfer = gate.set_up({**WEAKEST, "direction": direction})
    slowed = SLOWDOWN * transfer.switchover_s
    return replace(with_parameters(transfer, mux_switchover=slowed), switchover_s=slowed)


def with_the_doubled_delay_ignored():
    transfer = gate.set_up({**WEAKEST, "direction": "return", "switchover": "doubled"})
    return with_parameters(transfer, mux_switchover=transfer.switchover_s / 2)


# Control: (how to build it, checks that must fail, further checks that may fail with them)
CONTROLS = {
    "no storage bank": (without_bank, DIPPED, set()),
    "a fifth of the storage": (with_a_fifth_of_the_storage, DIPPED, set()),
    "slow mux on loss": (lambda: with_a_slow_mux("loss"), INTERRUPTED, {"Command span"}),
    "slow mux on return": (lambda: with_a_slow_mux("return"), INTERRUPTED, {"Command span"}),
    "no USB": (lambda: with_stimulus(USUAL, usb=[]),
               {*INTERRUPTED, "Supply paths", "Source handover", "Supply rail", "Declared conditions"}, set()),
    "command ends before the change": (lambda: with_stimulus(USUAL, door=[(0.34, 0.59)]), {"Command span", "Inactive outputs"}, set()),
    "command starts after the change": (lambda: with_stimulus(USUAL, door=[(0.9, 1.15)]), {"Command span", "Inactive outputs"}, set()),
    "second pulse": (lambda: with_stimulus(USUAL, door=[(0.5, 0.75), (0.85, 0.95)]), {"Command pulse width", "Inactive outputs"}, set()),
    "command 1 ms too short": (lambda: with_stimulus(USUAL, door=[(0.5, 0.749)]), {"Command width", "Command pulse width"}, set()),
    "command 1 ms too long": (lambda: with_stimulus(USUAL, door=[(0.5, 0.751)]), {"Command width", "Command pulse width"},
                              {"Inactive outputs"}),
    # At 100 mA the current of the second LED also exceeds the tolerance between path and load.
    "second output": (lambda: with_stimulus(USUAL, light=[(0.55, 0.65)]), {"Inactive outputs"}, {"Supply paths", "Source handover"}),
    "loss instead of return": (lambda: mislabelled(USUAL, direction="return"),
                               {"Source change", "Supply paths", "Declared conditions"}, set()),
    "return instead of loss": (lambda: mislabelled({**USUAL, "direction": "return"}, direction="loss"),
                               {"Source change", "Supply paths", "Source handover", "Declared conditions"}, set()),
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
def test_a_pass_does_not_prove_that_every_part_is_necessary():
    metrics, findings, _ = gate.assess(without_bank("typical"))
    assert not findings
    assert metrics["rail_min_v"] == pytest.approx(3.0413, abs=RAIL_TOLERANCE_V)


@requires_ngspice
def test_the_original_circuit_collapses_and_cuts_the_command(original_garage):
    metrics, findings, _ = gate.assess(gate.set_up(USUAL, original_garage))
    assert metrics["rail_min_v"] == pytest.approx(1.4, abs=0.1)
    assert metrics["contact_s"] == pytest.approx(0.101, abs=1e-3)
    # The historical deck also models only 2.5 of the declared 6.2 µs of dead time.
    assert checks_of(findings) == {*INTERRUPTED, "Command span", "Break before make"}
    assert any("contact closed 101" in finding for finding in findings)


# A lightly loaded rail stays above the new source, which hides the mux delay in the currents.
LIGHT = {"direction": "loss", "input_v": 30, "load_ma": 100, "corner": "high", "switchover": "typical"}


@pytest.fixture(scope="module")
def light():
    if not shutil.which("ngspice"):
        pytest.skip("requires ngspice")
    transfer = gate.set_up(LIGHT)
    run = gate.solve(transfer)
    assert not gate.judge(transfer, run)[1]
    return transfer, run


def test_a_run_counts_for_its_own_case_only(light):
    _, run = light
    for claimed, check in (({"input_v": 12}, "Declared conditions"), ({"load_ma": 500}, "Declared conditions"),
                           ({"corner": "low"}, "Declared conditions"), ({"corner": "nominal"}, "Declared conditions"),
                           ({"switchover": "doubled"}, "Break before make")):
        _, findings = gate.judge(gate.set_up({**LIGHT, **claimed}), run)
        assert checks_of(findings) == {check}, (claimed, findings)
    _, findings = gate.judge(gate.set_up({**WEAKEST, "switchover": "doubled"}), run)
    assert checks_of(findings) == {"Declared conditions", "Break before make"}


def test_a_takeover_that_the_voltages_do_not_explain_is_reported(light):
    """The new source of this case waits for the rail to fall; with a higher voltage it would have no reason to."""
    transfer, run = light
    metrics, _ = gate.judge(transfer, run)
    assert metrics["takeover_delay_s"] > 1e-4
    _, findings = gate.judge(transfer, tampered(run, "v(USB_3V3)", (0.6, 0.62), lambda v: v + 0.3))
    assert checks_of(findings) == {"Break before make"}


def test_the_required_width_does_not_follow_the_captured_command(monkeypatch):
    if not shutil.which("ngspice"):
        pytest.skip("requires ngspice")
    monkeypatch.setattr(gate, "pulses", lambda: {**pulses(), "door": 249.0})
    metrics, findings, _ = gate.assess(gate.set_up(USUAL))
    assert metrics["command_s"] == pytest.approx(0.249, abs=1e-5)
    assert checks_of(findings) == {"Command width"}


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


def with_samples_at(run, *moments):
    """Interpolate further samples, so that a defect can start or end exactly there."""
    data = {name: list(values) for name, values in run.data.items()}
    for moment in moments:
        i = bisect(data["time"], moment)
        share = (moment - data["time"][i - 1]) / (data["time"][i] - data["time"][i - 1])
        for values in data.values():
            values.insert(i, values[i - 1] + share * (values[i] - values[i - 1]))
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


@pytest.mark.parametrize(("vector", "window", "change", "expected"), [
    ("v(ACC_IN)", (0.3, 0.301), lambda v: v + 0.01, {"Declared conditions"}),
    ("v(USB_5V)", (0.58, 0.581), lambda v: v - 0.01, {"Declared conditions"}),
    ("i(Vload)", (0.9, 0.901), lambda v: 1.02 * v, {"Declared conditions"}),
    ("v(BUCK_3V3)", (0.58, 0.581), lambda v: 1.002 * v, {"Declared conditions"}),
], ids=["accessory", "usb", "load", "corner"])
def test_every_declared_condition_is_read_back_from_the_samples(good, vector, window, change, expected):
    transfer, run = good
    assert checks_of(gate.judge(transfer, tampered(run, vector, window, change))[1]) == expected


def test_an_early_takeover_is_found_even_if_the_sampled_gap_is_long_enough(good):
    """Without samples just before the old path lets go, the gap between samples exceeds the real one."""
    transfer, run = good
    change, _ = gate._observe_change(transfer, run)
    closes, opens = gate._gate_times(transfer, run, change)
    sparse = thinned(run, lambda t: not closes - 6e-6 < t < closes)
    early = tampered(sparse, "i(Vmux2)", (closes + 2e-6, opens), lambda v: 5e-3)
    metrics, findings = gate.judge(transfer, early)
    assert metrics["source_gap_s"] > transfer.switchover_s
    assert checks_of(findings) == {"Break before make"}
    assert any("before the declared delay allows" in finding for finding in findings)


def test_the_tolerances_of_both_ends_cannot_shorten_the_break(good):
    transfer, run = good
    change, _ = gate._observe_change(transfer, run)
    closes, opens = gate._gate_times(transfer, run, change)
    late, early = closes + 0.9 * gate.TIMING_TOLERANCE_S, opens - 0.9 * gate.TIMING_TOLERANCE_S
    dense = with_samples_at(run, late, early)
    assert not gate.judge(transfer, dense)[1]
    overlapping = tampered(tampered(dense, "i(Vmux1)", (closes, late), lambda v: 5e-3), "i(Vmux2)", (early, opens), lambda v: 5e-3)
    metrics, [finding] = gate.judge(transfer, overlapping)
    assert metrics["source_gap_s"] == pytest.approx(early - late) and early - late < transfer.switchover_s
    assert finding.startswith("Break before make: USB took over") and finding.endswith("declared 6.20 µs")


def test_a_break_without_samples_proves_nothing(good):
    transfer, run = good
    change, _ = gate._observe_change(transfer, run)
    closes, opens = gate._gate_times(transfer, run, change)
    metrics, findings = gate.judge(transfer, thinned(run, lambda t: not closes < t < opens))
    assert metrics["source_gap_s"] > transfer.switchover_s
    assert checks_of(findings) == {"Break before make"}
    assert "too far apart" in findings[0]


def test_slopes_that_point_below_the_minimum_are_reported(good):
    transfer, run = good
    first = next(i for i, t in enumerate(run.time) if t > 0.9)
    data = {**run.data, "v(3V3)": list(run.data["v(3V3)"])}
    data["v(3V3)"][first:first + 4] = [3.28, 3.06, 3.06, 3.28]
    metrics, findings = gate.judge(transfer, garage._Run(run.corner, data, run.p))
    assert metrics["rail_min_v"] > 3.05 and metrics["rail_dip_indicator_v"] < 3.0
    assert checks_of(findings) == {"Supply continuity"}


def test_an_old_path_that_never_conducted_is_named(good):
    transfer, run = good
    _, findings = gate.judge(transfer, tampered(run, "i(Vmux1)", (0.0, 1.25), lambda v: 0.0))
    assert checks_of(findings) == {"Break before make", "Supply paths", "Source handover"}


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
    solved = []

    def solve(deck, *_):
        solved.append(deck)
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
    assert len(solved) == 2 and provenance["deck_sha256"] == hashlib.sha256(solved[-1].encode()).hexdigest()
    assert provenance["deck_sha256"] == gate.GATE.expected(Case("usual", USUAL))["deck_sha256"][1]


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
    command = [sys.executable, "-m", "tracecad.circuits.garage.transfer"]
    ran = subprocess.run([*command, "--workers", "2", "--shard", "3/54", "--out", report],
                         cwd=ROOT, capture_output=True, text=True, check=False)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    part = MatrixReport.from_json(report.read_text())
    assert part.status == "incomplete" and len(part.results) == 2 and len(part.declared) == 108
    merged = subprocess.run([*command, "--merge", report], cwd=ROOT, capture_output=True, text=True, check=False)
    assert merged.returncode == 1 and merged.stdout.count(": not run") == 106
