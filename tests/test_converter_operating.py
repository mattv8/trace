"""Operating points that only the laws of the converter can confirm, and the balance of its power.

A solver accepts any point that meets its tolerances. One in which another source feeds a converter that cannot take
up current, an output that nothing holds, or power from nowhere looks like a result all the same.
"""

import random
import shutil
from dataclasses import replace

import converter_campaign as campaign
import numpy as np
import pytest
from converter_designs import (
    FAST,
    GENERIC,
    PROBES,
    REGULATOR,
    Converter,
    inner_states,
    mean,
    passive,
    random_converter,
    resistive,
    solve,
    switching,
    transient,
    with_parts,
)
from converter_designs import design as board
from converter_designs import waveforms as waves_of

from tracecad.sim.devices import DEVICES, buck_average, versions
from tracecad.sim.models import inspect

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
CONVERTERS = [GENERIC, REGULATOR, FAST, random_converter(random.Random(4)), random_converter(random.Random(8))]
IDS = ["generic", "regulator", "fast", "random 4", "random 8"]


def held_high(converter: Converter, share: float, ohm_share: float) -> dict[str, float]:
    """The operating point while another source of this voltage and resistance feeds the output."""
    other = {"id": "other", "net": "RAIL", "kind": "dc", "value": share * converter.output_v,
             "resistance_ohm": ohm_share * converter.output_v / converter.rated_a}
    found = solve(converter, {"analysis": "op", "loads": [], "sources": [converter.supply(), other]})
    return {name: float(values[0]) for name, values in found.items()}


@pytest.mark.parametrize("converter", CONVERTERS, ids=IDS)
@pytest.mark.parametrize("ohm_share", [0.05, 0.5, 20.0])
def test_a_converter_with_diode_emulation_takes_up_nothing(converter, ohm_share):
    for share in (1.02, 1.1, 1.5):
        point = held_high(converter, share, ohm_share)
        assert abs(point["inductor"]) < 1e-5 * converter.value("peak_limit")
        assert point["input"] == pytest.approx(converter.value("quiescent"), abs=1e-6 * converter.value("peak_limit"))
        assert point["output"] == pytest.approx(share * converter.output_v, rel=0.01)


@pytest.mark.parametrize("converter", CONVERTERS[:3], ids=IDS[:3])
def test_forced_pwm_takes_up_no_more_than_its_reverse_limit(converter):
    forced = replace(converter, parameters={**converter.parameters, "forced_pwm": 1.0})
    limit = 0.5 * converter.value("peak_limit")
    for share, ohm_share in ((1.02, 0.5), (1.2, 0.5)):
        point = held_high(forced, share, ohm_share)
        assert -limit < point["inductor"] < 0
        assert point["output"] == pytest.approx(converter.output_v, rel=0.01)


@pytest.mark.parametrize("analysis", ["op", "tran"])
def test_a_converter_that_stays_at_its_reverse_limit_is_refused_by_name(analysis):
    """Its pulses alternate there, so an average of a regular pattern would be up to 60 % beside the real one."""
    forced = replace(GENERIC, parameters={"forced_pwm": 1.0, "soft_start": 20e-6})
    other = {"id": "other", "net": "RAIL", "kind": "dc", "value": 2 * GENERIC.output_v, "resistance_ohm": 0.05}
    bench = {"analysis": analysis, "loads": [], "sources": [forced.supply(), other]}
    if analysis == "tran":
        bench |= {"duration_s": 400 * forced.period, "step_s": forced.period, "initial_v": {"RAIL": forced.output_v}}
    # Without a transient the solver may find no such point at all, which has a name of its own.
    with pytest.raises(ValueError, match="REVERSE_LIMIT: U4: " if analysis == "tran" else "REVERSE_LIMIT: U4: |OPERATING_POINT: "):
        solve(forced, bench)


def test_the_switching_form_keeps_to_the_reverse_limit():
    forced = replace(GENERIC, parameters={"forced_pwm": 1.0, "soft_start": 20e-6})
    other = {"id": "other", "net": "RAIL", "kind": "dc", "value": 2 * GENERIC.output_v, "resistance_ohm": 0.05}
    wave = transient(switching(forced, 0.0), 300 * forced.period, step=forced.period / 45, loads=[], sources=[forced.supply(), other],
                     initial_v={"RAIL": forced.output_v})
    assert -0.51 * forced.value("peak_limit") < wave["inductor"].min() < -0.49 * forced.value("peak_limit")


def test_a_point_that_the_converter_cannot_hold_is_refused_by_name(monkeypatch):
    """An aid of the operating point without an end sinks a current that no such converter would take."""
    monkeypatch.setattr(buck_average, "_AID_END", 1e6)
    with pytest.raises(ValueError, match="OPERATING_POINT: U4: "):
        held_high(REGULATOR, 1.1, 0.05)


def test_unplugging_a_disabled_converter_never_keeps_the_iteration_aid(tmp_path):
    """Check the solver samples themselves, before any refusal or selection for display."""
    converter = campaign.random_converter(9702)
    period = converter.period
    supply = campaign.dc("BUS", converter.input_v)
    supply["contact"] = {"closed_s": [[0, 8 * period]], "closed_ohm": 1e-3, "open_ohm": 1e9, "transition_s": period}
    circuit = campaign.design(converter, {"analysis": "tran", "sources": [supply, campaign.dc("ENABLE", 0)],
                                          "duration_s": 40 * period, "step_s": period, "loads": []})
    states = inner_states(circuit, ("in", "back", "below"), tmp_path, currents=("input",))
    assert min(states["back"]) >= -1e-12
    assert min(states["below"]) >= -1e-12
    # After opening, the 1 GΩ contact feeds the sloping part of the shutdown current, up to 1 V.
    expected = converter.input_v / (1 + 1e9 * converter.shutdown)
    opened = states["x"] >= 10 * period
    assert states["in"][opened] == pytest.approx(expected, abs=1e-3)
    assert states["input"][opened] == pytest.approx(expected * converter.shutdown, abs=1e-10)


@pytest.mark.parametrize("diode", ["back", "below"])
@pytest.mark.parametrize("analysis", ["op", "tran"])
def test_a_negative_body_current_is_refused_even_before_recording(monkeypatch, diode, analysis):
    """Only one body diode is wrong, and in the transient only before the first requested sample."""
    define = buck_average._define

    def with_fault(scope, label, expression):
        if label == diode:
            expression = f"(time>22u && time<25u ? -1u : ({expression}))" if analysis == "tran" else "-1u"
        return define(scope, label, expression)

    bench = {"analysis": analysis, "sources": [GENERIC.supply(value=0)], "loads": [resistive(1.0)]}
    if analysis == "tran":
        bench.update(duration_s=60e-6, step_s=50e-9, solver={"record_from_s": 50e-6})
    solve(GENERIC, bench)
    monkeypatch.setattr(buck_average, "_define", with_fault)
    with pytest.raises(ValueError, match="OPERATING_POINT: U4: ") as error:
        solve(GENERIC, bench)
    assert "initial_v" not in str(error.value)
    assert "at a start" not in str(error.value)


def test_a_stopped_stage_with_switch_drive_is_not_a_solution(monkeypatch):
    """At zero input the switch pin cannot reveal a stale drive left by the DC iteration."""
    define = buck_average._define

    def with_stale_drive(scope, label, expression):
        return define(scope, label, str(2 * GENERIC.value("peak_limit")) if label == "switched" else expression)

    bench = {"analysis": "op", "sources": [GENERIC.supply(value=0)], "loads": [resistive(1.0)]}
    solve(GENERIC, bench)
    monkeypatch.setattr(buck_average, "_define", with_stale_drive)
    with pytest.raises(ValueError, match="OPERATING_POINT: U4: "):
        solve(GENERIC, bench)


def test_a_precharged_start_refuses_stale_drive_before_recording(monkeypatch):
    """The invalid drive exists only at time zero, outside the requested waveform."""
    disabled = {"id": "disable", "kind": "dc", "net": "START", "value": 0.0}
    bench = {"analysis": "tran", "sources": [GENERIC.supply(value=0), disabled], "loads": [resistive(1e3)],
             "initial_v": {"RAIL": 0.2}, "duration_s": 60e-6, "step_s": 50e-9, "solver": {"record_from_s": 50e-6}}
    assert solve(GENERIC, bench)["x"][0] > 0
    define = buck_average._define

    def with_stale_drive(scope, label, expression):
        if label == "switched":
            expression = f"(time<=0 ? {-2 * GENERIC.value('peak_limit')} : 0)"
        return define(scope, label, expression)

    monkeypatch.setattr(buck_average, "_define", with_stale_drive)
    with pytest.raises(ValueError, match="OPERATING_POINT: U4: "):
        solve(GENERIC, bench)


def test_only_the_averaged_forms_judge_their_operating_point():
    class Part:
        ref, manifest, parameters = "U4", inspect("lmr36510a"), {}

    assert len(DEVICES["lmr36510a"].guards(Part, 0)) == len(DEVICES["buck_averaged"].guards(Part, 0)) == 1
    Part.parameters = {"forced_pwm": 1.0}
    assert len(DEVICES["buck_averaged"].guards(Part, 0)) == 2
    for version in list(versions("lmr36510a"))[:-1]:
        Part.manifest = {**inspect("lmr36510a"), "version": version}
        assert DEVICES["lmr36510a"].guards(Part, 0) == []


@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("converter", [GENERIC, REGULATOR], ids=IDS[:2])
def test_a_transient_that_starts_there_stays_there(converter, method):
    other = {"id": "other", "net": "RAIL", "kind": "dc", "value": 1.1 * converter.output_v, "resistance_ohm": 0.1}
    wave = solve(converter, {"analysis": "tran", "duration_s": 2e-3, "step_s": 5e-5, "solver": {"method": method},
                             "loads": [resistive(1e3)], "sources": [converter.supply(), other]})
    assert abs(wave["inductor"]).max() < 1e-3 * converter.value("peak_limit")
    assert wave["output"] == pytest.approx(wave["output"][0], rel=1e-3)


FORMS = pytest.mark.parametrize("form", ["averaged", "switching"])
ABOVE_THE_INPUT = [
    (replace(GENERIC, parameters={"soft_start": 20e-6}), 13.5),
    (replace(REGULATOR, vin=12.0, parameters={"soft_start": 20e-6}), 13.56),
    # The set point lies above the input, so the converter asks for current and its high side stays on.
    (replace(GENERIC, top_ohm=177.5e3, parameters={"soft_start": 20e-6}), 12.3),
    (replace(GENERIC, top_ohm=177.5e3, parameters={"soft_start": 20e-6}), 13.5),
]


@FORMS
@pytest.mark.parametrize(("converter", "held_v"), ABOVE_THE_INPUT, ids=["generic", "regulator", "high side", "both"])
def test_an_output_above_the_input_gives_its_current_to_the_input_once(form, converter, held_v):
    """What the inductor brings arrives at the input, and what the pin has more than the input is lost on the way."""
    other = {"id": "other", "net": "RAIL", "kind": "dc", "value": held_v, "resistance_ohm": 0.5}
    period, end = converter.period, 300 * converter.period
    step = period / 45 if form == "switching" else period
    wave = transient(switching(converter, 0.0) if form == "switching" else converter, end, step=step, loads=[],
                     sources=[converter.supply(), other], initial_v={"RAIL": held_v})
    window = 200 * period, end
    coil, supply = mean(wave, "inductor", *window), mean(wave, "input", *window)
    assert coil < -0.3
    # In every off-time a part of the current may flow from ground. That is little at the longest duty cycle.
    assert supply == pytest.approx(coil, rel=0.015)
    lost = converter.vin * supply - mean({**wave, "power": wave["phase"] * wave["inductor"]}, "power", *window)
    assert 0 < lost < 1.1 * converter.value("diode_voltage") * abs(coil)


def test_both_forms_agree_above_the_input():
    for converter, held_v in ABOVE_THE_INPUT:
        other = {"id": "other", "net": "RAIL", "kind": "dc", "value": held_v, "resistance_ohm": 0.5}
        end = 300 * converter.period
        bench = {"loads": [], "sources": [converter.supply(), other], "initial_v": {"RAIL": held_v}}
        slow = transient(converter, end, step=converter.period, **bench)
        fast = transient(switching(converter, 0.0), end, step=converter.period / 45, **bench)
        # The averaged form bounds the conductance of its diodes. Their voltage is right within 50 mV.
        assert slow["inductor"][-1] == pytest.approx(mean(fast, "inductor", 0.7 * end, end), abs=0.05 / 0.5)


@FORMS
def test_an_unplugged_input_stays_below_the_charged_output(form):
    """The input keeps a small capacitor and a load. The converter runs in dropout and may not feed the input uphill.

    At first the inductor swings, because its current is reversed while the high side is on. That may lift the input.
    """
    converter = replace(REGULATOR, vin=6.0, parameters={"soft_start": 20e-6})
    unplugged, end = 0.1e-3, 1.1e-3
    supply = converter.supply(resistance_ohm=0.01, contact={"closed_s": [[0, unplugged]], "closed_ohm": 1e-3, "open_ohm": 1e9,
                                                            "transition_s": 1e-6})
    step = converter.period / 45 if form == "switching" else 5e-6
    bench = {"analysis": "tran", "duration_s": end, "step_s": step, "solver": {"max_step_s": step}, "sources": [supply],
             "loads": [resistive(2e3), {"net": "FEED", "id": "hanging", "resistance_ohm": 60.0}], "initial_v": {"RAIL": converter.output_v},
             "probes": [*PROBES, {"id": "feed", "kind": "voltage", "net": "FEED"}]}
    circuit = board(switching(converter, 0.0) if form == "switching" else converter, bench)
    wave = waves_of(with_parts(circuit, passive("C5", "capacitor", "FEED", "RETURN", 4.7e-6)))
    hanging = (wave["x"] > 0.4e-3) & (wave["x"] < 0.8e-3)
    assert np.all(wave["feed"][hanging] < wave["output"][hanging])
    # The load of the input now comes from the output capacitor, and both stay together.
    assert wave["feed"][hanging] == pytest.approx(wave["output"][hanging], rel=0.03)
    charge = converter.capacitance * (converter.output_v - wave["output"][-1]) + 4.7e-6 * (6.0 - wave["feed"][-1])
    drawn = np.trapezoid(wave["feed"][wave["x"] > unplugged], wave["x"][wave["x"] > unplugged]) / 60.0
    assert charge == pytest.approx(drawn, rel=0.05)
