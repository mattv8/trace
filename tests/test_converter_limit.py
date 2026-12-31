"""The current limit of the LMR36510A that gives its slope compensation back, against TI's data sheet SNVSBD7B, in both forms.

Section 7.3.3: the low-side limit sets the largest load (equation 1), and the high side trips first only under some
conditions, such as high input voltages. Equation 5 with M = 0.625 stands for a ramp of 0.8 A per clock period.
"""

import math
import re
import shutil
from dataclasses import replace

import numpy as np
import pytest
from converter_designs import (
    PROBES,
    RECOVERING,
    RECOVERY,
    REGULATOR,
    Converter,
    current,
    design,
    inner_states,
    mean,
    reference_control,
    reference_plant,
    resistive,
    solve,
    switching,
    transient,
    waveforms,
)
from converter_reference import dropout_voltage, ripple_current

from tracecad.sim import service
from tracecad.sim.compiler import compile_circuit
from tracecad.sim.contracts import SimulationSpec
from tracecad.sim.devices import buck_controller, versions

needs_ngspice = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
FORMS = pytest.mark.parametrize("form", ["averaged", "switching"])
WEAKEST = {"peak_limit": 1.6, "valley_limit": 1.0}  # Both minima of table 6.5.
OUTPUT_3V3 = {"top_ohm": 46.4e3, "capacitance": 48e-6}


def part(clock: float = 400e3, ramp_a: float = 0.8, **changes: float) -> Converter:
    """The recovering regulator with a clock, and a ramp in amperes per period of that clock."""
    parameters = {"switching_frequency": clock, "slope_compensation": ramp_a * clock, **changes}
    return replace(RECOVERING, parameters=RECOVERING.parameters | parameters)


def settled_output(converter: Converter, form: str, load_a: float, settle: int = 800) -> float:
    if form == "averaged":
        return solve(converter, {"analysis": "op", "loads": [current(load_a)]})["output"][0]
    pulsed, start = switching(converter, load_a), min(converter.output_v, 0.93 * converter.vin)
    period = pulsed.period
    wave = transient(pulsed, (settle + 100) * period, step=period / 40, record_from=(settle - 100) * period,
                     loads=[current(load_a)], initial_v={"RAIL": start})
    return mean(wave, "output", settle * period, (settle + 100) * period)


@needs_ngspice
@FORMS
@pytest.mark.parametrize("vin", [5.0, 7.0, 12.0])
@pytest.mark.parametrize(("clock", "ramp_a"), [(340e3, 0.96), (400e3, 0.8)])
def test_the_weakest_part_carries_the_load_of_equation_1(form, vin, clock, ramp_a):
    converter = replace(part(clock, ramp_a, **WEAKEST), vin=vin, **OUTPUT_3V3)
    largest = WEAKEST["valley_limit"] + ripple_current(vin, converter.output_v, converter.inductance, clock) / 2
    assert settled_output(converter, form, 0.97 * largest) == pytest.approx(converter.output_v, rel=0.01)


@needs_ngspice
@FORMS
@pytest.mark.parametrize(("limits", "load_a"), [({}, 1.0), ({}, 1.28), (WEAKEST, 0.8), (WEAKEST, 0.95)])
def test_the_longest_pulse_sets_the_dropout_and_not_the_limit(form, limits, load_a):
    converter = replace(part(**limits), vin=4.5)
    expected = dropout_voltage(converter.vin, load_a, reference_plant(converter, 1.0), reference_control(converter))
    assert settled_output(converter, form, load_a) == pytest.approx(expected, rel=0.003)


@needs_ngspice
@FORMS
def test_a_pulse_beyond_one_period_still_lowers_the_limit(form):
    """With a low limit the late share of the ramp ends the pulse before the longest on-time does."""
    converter, load_a = replace(part(peak_limit=1.2, valley_limit=1.0), vin=4.5), 0.95
    unlimited = dropout_voltage(converter.vin, load_a, reference_plant(converter, 1.0), reference_control(converter))
    late_a = 0.225 * 0.8  # Amperes per period beyond the first.
    on_time = (1 + (1.2 - load_a) / late_a) * converter.period
    limited = dropout_voltage(converter.vin, load_a, reference_plant(converter, 1.0),
                              replace(reference_control(converter), maximum_on=on_time))
    assert limited < unlimited - 5e-3
    # The limit recovers over 200 pulses, and each of them takes more than two periods here.
    assert settled_output(converter, form, load_a, settle=3000) == pytest.approx(limited, abs=4e-3)


@needs_ngspice
@pytest.mark.parametrize(("form", "steps"), [("averaged", 2), ("switching", 25), ("switching", 50), ("switching", 100)])
def test_the_limit_recovers_over_200_pulses_after_the_duty_cycle_has_changed(form, steps, tmp_path):
    """The command gets back the ramp of the last pulses, averaged. Neither the form nor the step may change how fast."""
    converter, load_a = replace(part(), vin=24.0), 0.6
    pulsed = switching(converter, load_a) if form == "switching" else converter
    period, dropped = pulsed.period, 500 * pulsed.period
    line = converter.supply(kind="pwl", points=[[0, 24.0], [dropped, 24.0], [dropped + 1e-6, 8.0], [1500 * period, 8.0]])
    start = {"initial_v": {"RAIL": converter.output_v}} if form == "switching" else {}
    bench = {"analysis": "tran", "duration_s": 1500 * period, "step_s": period / steps, "loads": [current(load_a)], "probes": PROBES,
             "sources": [line], "solver": {"method": "trap", "max_step_s": period / steps}, **start}
    states = inner_states(design(pulsed, bench), ("returned",), tmp_path)
    share = states["returned"] / (100 if form == "switching" else 1)
    before, after, end = (float(np.interp(moment * period, states["x"], share)) for moment in (499, 700, 1499))
    assert end - before > 0.35
    passed = math.log((end - before) / (end - after))
    assert passed == pytest.approx(1.0, abs=0.08)


@needs_ngspice
@pytest.mark.parametrize("steps", [10, 25, 50, 100])
def test_the_average_follows_short_pulses_that_come_after_long_ones(steps, tmp_path):
    """Into a short circuit the first pulses are as short as they can be and begin between two clock edges."""
    pulsed = switching(replace(part(peak_limit=2.2, valley_limit=1.43), vin=12.0), 0.0)
    period, averaged_over = pulsed.period, pulsed.value("slope_recovery")
    bench = {"analysis": "tran", "duration_s": 600 * period, "step_s": period / steps, "loads": [resistive(0.02)], "probes": PROBES,
             "sources": [pulsed.supply()], "solver": {"method": "trap", "max_step_s": period / steps}}
    states = inner_states(design(pulsed, bench), ("high", "returned"), tmp_path)
    moment, high = states["x"] / period, states["high"] > 0.5
    begins, ends = (np.flatnonzero(edge) + 1 for edge in (~high[:-1] & high[1:], high[:-1] & ~high[1:]))
    average, found = 0.0, []
    for begin, end in zip(begins, ends, strict=False):
        average += (min(moment[end] - moment[begin], 1.0) - average) * -math.expm1(-1 / averaged_over)
        found.append((average, states["returned"][end] / 100))
    expected, returned = np.array(found).T
    assert returned[-1] > 0.05
    assert np.abs(returned - expected).max() < 2e-3


@needs_ngspice
def test_figure_7_6_the_peak_of_a_short_circuit_burst_rises_as_slowly_as_the_average(tmp_path):
    """SNVSBD7B figure 7-6: at a constant valley of 1.43 A the peak creeps up to 2.20 A, with 5.7 and 6.5 ms in two bursts.

    TI does not state the input voltage. It sets the size of the rise, but hardly its duration, so only that is compared.
    """
    pulsed = switching(replace(part(peak_limit=2.2, valley_limit=1.43), vin=24.0), 0.0)
    step, duration = pulsed.period / 20, 16e-3
    bench = {"analysis": "tran", "duration_s": duration, "step_s": step, "loads": [resistive(0.02)], "probes": PROBES,
             "sources": [pulsed.supply()], "solver": {"method": "trap", "max_step_s": step}}
    states = inner_states(design(pulsed, bench), ("high",), tmp_path, ("inductor",))
    high = states["high"] > 0.5
    ends = np.flatnonzero(high[:-1] & ~high[1:]) + 1
    moment, peak = states["x"][ends], states["inductor"][ends]
    limited = moment > 0.5e-3
    moment, peak = moment[limited], peak[limited]

    def misfit(constant: float) -> float:
        shape = np.column_stack([np.ones_like(moment), np.exp(-moment / constant)])
        return float(np.linalg.lstsq(shape, peak, rcond=None)[1][0])

    constants = np.arange(2e-3, 15e-3, 0.1e-3)
    assert constants[np.argmin([misfit(constant) for constant in constants])] == pytest.approx(6.1e-3, rel=0.25)
    assert peak[-1] - peak[0] > 0.05


@needs_ngspice
@pytest.mark.parametrize(("clock", "ramp_a", "changes"), [
    (400e3, 0.8, {}), (400e3, 0.8, WEAKEST), (340e3, 0.96, {}), (340e3, 0.96, WEAKEST),
    (400e3, 0.8, WEAKEST | {"forced_pwm": 1.0}), (400e3, 0.8, WEAKEST | {"slope_after_period": 0.0}),
    (400e3, 0.8, WEAKEST | {"slope_after_period": 1.0}), (400e3, 0.8, WEAKEST | {"slope_recovery": 0.0}),
], ids=["typical", "weakest", "slow-typical", "slow-weakest", "forced-pwm", "recovery-alone", "full-late-ramp", "late-ramp-alone"])
def test_both_forms_agree_while_the_input_is_lost(clock, ramp_a, changes):
    converter, load_a, lost, end = replace(part(clock, ramp_a, **changes), vin=12.0), 0.9, 0.15e-3, 0.75e-3
    waves = []
    for pulsed, steps in ((converter, 2), (switching(converter, load_a), 40)):
        step = converter.period / steps
        fall = converter.supply(kind="pwl", resistance_ohm=0.05, points=[[0, 12.0], [lost, 12.0], [end, 3.5]])
        waves.append(waveforms(design(pulsed, {
            "analysis": "tran", "duration_s": end, "step_s": step, "loads": [current(load_a)], "probes": PROBES, "sources": [fall],
            "initial_v": {"RAIL": converter.output_v}, "solver": {"max_step_s": step}})))
    moments = np.linspace(0.2e-3, 0.74e-3, 55)
    averaged, pulsed = (np.interp(moments, wave["x"], wave["output"]) for wave in waves)
    assert min(averaged[0], pulsed[0]) > 0.5 * converter.output_v
    assert min(averaged[-1], pulsed[-1]) > 0.1 * converter.output_v
    assert np.abs(averaged - pulsed).max() < 15e-3


@needs_ngspice
@pytest.mark.parametrize("form", ["averaged", "switching"])
def test_the_average_stays_while_the_converter_is_off(form, tmp_path):
    """Only pulses change it. TI's simulation model keeps it on a capacitor in the same way.

    The small output capacitor is soon empty. A formula for the pulses alone would then ask for new ones.
    """
    converter, load_ohm = replace(part(), vin=12.0, capacitance=10e-6), 10.0
    pulsed = switching(converter, converter.output_v / load_ohm) if form == "switching" else converter
    off, on, end = 0.3e-3, 1.3e-3, 1.6e-3
    enable = {"id": "enable", "net": "START", "kind": "pwl", "value": 5.0,
              "points": [[0, 5.0], [off, 5.0], [off + 1e-6, 0.0], [on, 0.0], [on + 1e-6, 5.0]]}
    step = pulsed.period / (50 if form == "switching" else 4)
    bench = {"analysis": "tran", "duration_s": end, "step_s": step, "loads": [resistive(load_ohm)], "probes": PROBES,
             "sources": [converter.supply(), enable], "initial_v": {"RAIL": converter.output_v}, "solver": {"method": "trap", "max_step_s": step}}
    states = inner_states(design(pulsed, bench), ("run", "returned"), tmp_path)
    share = states["returned"] / (100 if form == "switching" else 1)
    running, stopped = states["x"] < off, (states["x"] > off + 20e-6) & (states["x"] < on)
    assert states["run"][running].min() > 0.5 > states["run"][stopped].max()
    assert share[stopped].min() > 0.4
    assert np.ptp(share[stopped]) < 1e-4
    assert np.ptp(share[running]) > 1e-3


def compiled_deck(converter: Converter, **changes) -> str:
    """Compile the internal equations with the requested starting conditions."""
    bench = {"analysis": "tran", "duration_s": 1e-3, "step_s": 1e-6, "probes": PROBES, "sources": [converter.supply()], "loads": []}
    bench.update(changes)
    circuit = design(converter, bench)
    spec = SimulationSpec.model_validate(circuit["simulation_spec"]).model_dump(exclude_none=True)
    [bench] = spec["testbenches"]
    return compile_circuit({**circuit, "simulation_spec": spec}, bench, bench["corners"][0])["deck"]


@pytest.mark.parametrize("parameters", [RECOVERY, {"slope_recovery": 200.0}, {"slope_after_period": 1.0}])
def test_with_diode_emulation_the_voltage_definitions_of_a_pulse_form_no_loop(parameters):
    """Without an output voltage the drop alone sets duty; following duty within an instant made both cancel just beyond duty = pulse.

    The solver divided by what rounding left of 1 - 1, ending 1.6 % of x86-64 runs of a board whose converter was still off.
    Forced PWM is not covered: its stretched off-time drop still follows duty, as in the released form.
    This sees only voltage definitions, not paths through current sources or the outside circuit; the four circuits of
    test_load_steps_and_dips_behind_a_source_resistance_finish cover the path through the input.
    """
    deck = compiled_deck(replace(REGULATOR, parameters=parameters))
    definitions = dict(re.findall(r"^bbuck(\w+?)z\d+ buck\1z\d+ 0 v=(.*)$", deck, re.MULTILINE))
    assert {"duty", "rise", "pulse", "peak", "centre", "ontime"} <= definitions.keys()
    assert "drop" not in definitions
    uses = {name: set(re.findall(r"v\(buck(\w+?)z\d+(?:,0)?\)", formula)) & definitions.keys()
            for name, formula in definitions.items()}
    for name in definitions:
        seen, pending = set(), list(uses[name])
        while pending:
            dependency = pending.pop()
            if dependency not in seen:
                seen.add(dependency)
                pending.extend(uses[dependency])
        assert name not in seen


def settled_in_both_forms(converter: Converter, load_a: float) -> list[float]:
    """The output of the averaged and of the switching form, averaged over the last 100 of 2400 clock periods."""
    period, end = converter.period, 2400 * converter.period
    outputs = []
    for pulsed, step in ((converter, 2 * period), (switching(converter, load_a), period / 40)):
        wave = transient(pulsed, end, step=step, record_from=end - 200 * period, loads=[current(load_a)],
                         initial_v={"RAIL": min(converter.output_v, 0.9 * converter.vin)})
        outputs.append(mean(wave, "output", end - 100 * period, end))
    return outputs


@needs_ngspice
@pytest.mark.parametrize(("limits", "options", "vin", "load"), [
    (WEAKEST, RECOVERY, 4.5, 1.05),
    (WEAKEST, RECOVERY | {"slope_after_period": 1.0}, 4.5, 1.05),
    ({}, RECOVERY | {"slope_after_period": 0.0}, 5.0, 0.5),
    (WEAKEST, RECOVERY | {"slope_after_period": 0.0}, 4.5, 1.15),
], ids=["weakest-ti", "weakest-full-late", "typical-no-late", "weakest-no-late-in-overload"])
def test_both_forms_agree_where_dropout_meets_the_valley_limit(limits, options, vin, load):
    """The valley limit caps the peak also when dropout stretches the pulse, and without a late ramp the limit stays where one period left it."""
    converter = replace(REGULATOR, vin=vin, top_ohm=80.4e3, capacitance=30e-6,
                        parameters=REGULATOR.parameters | limits | options)
    outputs = settled_in_both_forms(converter, load)
    assert min(outputs) > 0.1 * converter.output_v
    assert abs(outputs[0] - outputs[1]) < 0.012
    if limits == WEAKEST and options == RECOVERY:
        assert max(outputs) < 3.9


@needs_ngspice
def test_the_longest_pulse_can_end_below_the_least_peak():
    """A pulse begins below the 0.3 A valley limit and ends at about 0.7 A on maximum on-time, below the 0.9 A least peak.

    These values are outside the published ones but accepted.
    """
    converter = replace(REGULATOR, vin=4.5, top_ohm=80.4e3, capacitance=30e-6,
                        parameters=RECOVERY | {"valley_limit": 0.3, "minimum_peak": 0.9})
    averaged, pulsed = settled_in_both_forms(converter, 0.5)
    assert abs(averaged - pulsed) < 0.02
    assert averaged < 3.2


@needs_ngspice
@pytest.mark.parametrize("load_a", [1.0, 1.28], ids=["below-the-valley-limit", "at-the-valley-limit"])
def test_in_dropout_the_average_follows_the_pulses_and_not_the_clock(load_a, tmp_path):
    """The recovery counts pulses, whose period grows beyond the clock period in dropout.

    At the valley limit of 1.3 A that limit stretches the period as well. Both reasons together stretch it once, not twice.
    """
    converter = replace(part(slope_recovery=50.0), vin=12.0, top_ohm=80.4e3)
    period, fall, end = converter.period, 100 * converter.period, 700 * converter.period
    source = converter.supply(kind="pwl", points=[[0, 12.0], [fall, 12.0], [fall + 1e-6, 4.5], [end, 4.5]])
    results, recovered = {}, {}
    for form in ("averaged", "switching"):
        pulsed = switching(converter, load_a) if form == "switching" else converter
        step = period / (40 if form == "switching" else 2)
        bench = {"analysis": "tran", "duration_s": end, "step_s": step, "loads": [current(load_a)], "probes": PROBES,
                 "sources": [source], "initial_v": {"RAIL": converter.output_v}, "solver": {"max_step_s": step}}
        labels = ("returned", "high") if form == "switching" else ("returned",)
        states = inner_states(design(pulsed, bench), labels, tmp_path)
        share = states["returned"] / (100 if form == "switching" else 1)
        before, after, final = (float(np.interp(moment * period, states["x"], share)) for moment in (100, 200, 699))
        results[form], recovered[form] = 100 * period / math.log((final - before) / (final - after)), final
        if form == "switching":
            high = states["high"] > 0.5
            edges = states["x"][np.flatnonzero(~high[:-1] & high[1:]) + 1]
            pulse_period = float(np.median(np.diff(edges[edges > 200 * period])))
    for constant in results.values():
        assert constant == pytest.approx(50 * pulse_period, rel=0.1)
        assert constant > 1.5 * 50 * period
    assert recovered["averaged"] == pytest.approx(recovered["switching"], abs=0.02)


SMALL_INPUT_CAPACITOR = {"value": 10e-6, "esr_ohm": 3e-3, "esl_h": 1e-9}
# Each one ended every run with "Timestep too small". `steps` are solver steps per clock period, `ramp_a` amperes per period.
ONCE_STOPPED = {
    "load-step-weakest": {
        "event": "load step", "vin": 4.066, "source_ohm": 0.5, "load_a": 1.091, "steps": 0.5, "top_ohm": 46.4e3, "capacitance": 200e-6,
        "clock": 400e3, "ramp_a": 0.96, "input_capacitor": SMALL_INPUT_CAPACITOR,
        "parameters": WEAKEST | {"slope_recovery": 50.0, "slope_after_period": 0.225}},
    "load-step-no-late-ramp": {
        "event": "load step", "vin": 3.9, "source_ohm": 0.2, "load_a": 1.0, "steps": 4, "top_ohm": 46.4e3, "capacitance": 200e-6,
        "clock": 340e3, "ramp_a": 0.80, "input_capacitor": SMALL_INPUT_CAPACITOR,
        "parameters": {"slope_recovery": 50.0, "slope_after_period": 0.0}},
    "load-step-nearly-frozen-recovery": {
        "event": "load step", "vin": 3.9, "source_ohm": 0.5, "load_a": 1.25, "steps": 0.5, "top_ohm": 46.4e3, "capacitance": 800e-6,
        "clock": 400e3, "ramp_a": 0.64, "input_capacitor": {"value": 220e-6, "esr_ohm": 0.2},
        "parameters": {"slope_recovery": 1e5, "slope_after_period": 1.0}},
    "input-dip": {
        "event": "input dip", "vin": 5.0, "source_ohm": 0.2, "load_a": 1.42, "steps": 2, "top_ohm": 80.4e3, "capacitance": 48e-6,
        "clock": 460e3, "ramp_a": 0.96, "input_capacitor": SMALL_INPUT_CAPACITOR,
        "parameters": {"slope_recovery": 50.0, "slope_after_period": 1.0}},
}


def load_step_bench(converter: Converter, case: dict) -> dict:
    """The load rises from 0.05 A for a millisecond, at a constant input behind its source resistance."""
    edge, load_a = converter.period / 5, case["load_a"]
    demand = {"net": "RAIL", "id": "load", "current": {"kind": "pwl", "value": 0.05, "knee_v": 0.3, "points": [
        [0, 0.05], [1e-3, 0.05], [1e-3 + edge, load_a], [2e-3, load_a], [2e-3 + edge, 0.05]]}}
    return {"duration_s": 3e-3, "loads": [demand], "sources": [converter.supply(resistance_ohm=case["source_ohm"])],
            "initial_v": {"RAIL": min(converter.output_v, 0.9 * converter.vin)}}


def input_dip_bench(converter: Converter, case: dict) -> dict:
    """The input falls to 3.12 V under a resistive load and comes back."""
    begins, fall, low, vin = 0.15e-3, 2.44e-3, 3.12, converter.vin
    dip = [[0, vin], [begins, vin], [begins + fall / 4, low], [begins + fall, low], [begins + 1.25 * fall, vin]]
    return {"duration_s": begins + 1.25 * fall + 1e-3, "loads": [resistive(converter.output_v / case["load_a"])],
            "sources": [converter.supply(kind="pwl", resistance_ohm=case["source_ohm"], points=dip)],
            "initial_v": {"RAIL": converter.output_v}}


@needs_ngspice
@pytest.mark.parametrize("case", ONCE_STOPPED.values(), ids=ONCE_STOPPED.keys())
def test_load_steps_and_dips_behind_a_source_resistance_finish(case):
    """The current of a pulse pulls the input down behind 0.2 to 0.5 ohm, and the pulse formulas read that voltage.

    With on-times beyond one period this made them so steep within one instant that the solver gave up at any step size. Each of
    these circuits ended every one of 12 runs on ngspice 47 (arm64) and on ngspice 45.2 (x86-64).
    """
    converter = replace(part(case["clock"], case["ramp_a"], **case["parameters"]), vin=case["vin"], top_ohm=case["top_ohm"],
                        capacitance=case["capacitance"])
    event = load_step_bench(converter, case) if case["event"] == "load step" else input_dip_bench(converter, case)
    step = converter.period / case["steps"]
    wave = waveforms(design(converter, {"analysis": "tran", "step_s": step, "probes": PROBES, "solver": {"max_step_s": step}, **event},
                            case["input_capacitor"]))
    assert wave["x"][-1] == pytest.approx(event["duration_s"])
    assert -0.1 <= wave["output"].min() and wave["output"].max() <= case["vin"] + 0.5


def test_at_time_zero_the_average_has_the_rate_of_the_pulses():
    """An AC analysis linearises the branch of time zero."""
    deck = compiled_deck(replace(REGULATOR, parameters=RECOVERY))
    [formula] = re.findall(r"^bbuckreturnedz\d+ .* i=(.*)$", deck, re.MULTILINE)
    match = re.match(r"time>0 \? 1u\*v\(buckrunz\d+\)\*(.*)\*\(min\(v\(buckontimez\d+\),1\)"
                     r".* : 1u\*max\((.*),[^,()]+\)\*\(", formula)
    assert match is not None
    assert match.group(1) == match.group(2)


@FORMS
def test_an_undeclared_output_voltage_tells_nothing_about_earlier_pulses(form):
    """An external source does not declare the output's history to the converter."""
    converter = replace(REGULATOR, parameters=RECOVERY)
    if form == "switching":
        converter = switching(converter, 0.5)
    backup = {"id": "backup", "net": "RAIL", "kind": "dc", "value": converter.output_v, "resistance_ohm": 1.0}
    declared = compiled_deck(converter, initial_v={"RAIL": converter.output_v})
    undeclared = compiled_deck(converter, sources=[converter.supply(), backup])
    phase_only = compiled_deck(converter, initial_v={"PHASE": converter.output_v},
                               sources=[converter.supply(), backup | {"resistance_ohm": 0.1}])
    [output] = re.findall(r"^resr1 (\d+) esr1 ", declared, re.MULTILINE)
    [held] = re.findall(r"^bbuckreturnedz\d+ .* i=(.*)$", declared, re.MULTILINE)
    [unheld] = re.findall(r"^bbuckreturnedz\d+ .* i=(.*)$", undeclared, re.MULTILINE)
    [phase] = re.findall(r"^bbuckreturnedz\d+ .* i=(.*)$", phase_only, re.MULTILINE)
    start = held.split(" : 1m*", 1)[1]
    unknown = unheld.split(" : 1m*", 1)[-1] if form == "switching" else unheld.split(" : ", 1)[1]
    assert "buckssz" in start and f"v({output},0)" in start
    assert "buckssz" not in unknown and f"v({output},0)" not in unknown
    if form == "switching":
        assert re.fullmatch(r"\(100\.0\*0-v\(buckreturnedz\d+\)\)", unknown)
    phase_start = phase.split(" : 1m*", 1)[1]
    assert "buckssz" not in phase_start and f"v({output},0)" not in phase_start
    target = r"100\.0\*0" if form == "switching" else "0"
    assert re.fullmatch(rf"\({target}-v\(buckreturnedz\d+\)\)", phase_start)


@pytest.mark.parametrize("model", ["lmr36510a", "lmr36510a_switching"])
def test_only_the_newest_version_can_give_the_ramp_back(model):
    converter = REGULATOR if model == "lmr36510a" else switching(REGULATOR, 0.5)
    circuit = design(replace(converter, parameters=converter.parameters | RECOVERY),
                     {"analysis": "tran", "duration_s": 1e-3, "step_s": 1e-6, "probes": PROBES, "sources": [converter.supply()], "loads": []})
    *earlier, newest = (release["digest"] for release in versions(model).values())
    assert service.compile_report(circuit, {})["models"]["U4"] == newest
    for digest in earlier:
        circuit["simulation_spec"]["bindings"]["U4"]["digest"] = digest
        report = service.compile_report(circuit, {})
        assert report["status"] == "unavailable" and "INVALID_BINDING: U4: unsupported model parameters" in report["limitations"]


@pytest.mark.parametrize(("parameters", "message"), [
    ({"slope_recovery": 0.5}, "declare 0 or at least 1"), ({"slope_recovery": -1.0}, "invalid converter parameter"),
    ({"slope_recovery": 1e6}, "invalid converter parameter"), ({"slope_after_period": 1.1}, "invalid converter parameter")])
def test_a_share_or_a_number_of_pulses_that_means_nothing_is_refused(parameters, message):
    with pytest.raises(ValueError, match=message):
        buck_controller.validate(parameters)
