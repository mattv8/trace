import json
import shutil
from dataclasses import replace

import pytest

from tracecad.circuits.garage import model as garage_model
from tracecad.circuits.garage import sensitivity as garage_sensitivity
from tracecad.circuits.garage.model import GarageSettings, _parameters, netlist
from tracecad.circuits.garage.parts import PARTS
from tracecad.circuits.garage.rmt import pulses
from tracecad.circuits.garage.sensitivity import (
    Input,
    _refined,
    predict,
    solve_transfer,
    transfer_problem,
)
from tracecad.cli import example
from tracecad.sim.characterization.series import Point, Series
from tracecad.sim.matrix import Case, solver_build
from tracecad.sim.study.engine import REFINEMENT
from tracecad.sim.study.space import Space


def efficiency():
    return Input(
        Series("efficiency", "U2", "LMR36510ADDAR", "ratio", "estimate", "test estimate",
               "input_v", {"output_v": 3.3, "load_a": 0.2, "temperature_c": 25.0},
               (Point(12.0, 0.8, 0.1),)),
        {"input_v": 12.0, "output_v": 3.3, "load_a": 0.2, "temperature_c": 25.0},
    )


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_actual_solver_variants_and_frozen_provenance():
    result = predict(example("garage-controller"), GarageSettings(voltage=12, load_ma=200).model_dump(),
                     pulses(), [efficiency()])
    nominal, low, high = result.runs
    assert [run.name for run in result.runs] == ["nominal", "efficiency:U2-low", "efficiency:U2-high"]
    assert len(nominal.vectors["time"]) > 1001
    assert low.vectors["i(Vacc)"][-1] != high.vectors["i(Vacc)"][-1]
    assert nominal.deck_sha256 != low.deck_sha256
    assert nominal.conditions_json == low.conditions_json
    assert nominal.solver_version.startswith("ngspice-")
    with pytest.raises(TypeError):
        nominal.vectors["time"] = ()


def test_rejects_duplicate_and_wrong_temperature():
    item = efficiency()
    settings = GarageSettings(voltage=12, load_ma=200).model_dump()
    with pytest.raises(ValueError):
        predict(example("garage-controller"), settings, pulses(), [item, item])
    settings["temperature_c"] = 30
    with pytest.raises(ValueError):
        predict(example("garage-controller"), settings, pulses(), [item])


@pytest.mark.parametrize(("condition", "value"), [
    ("input_v", 13.0), ("input_v", 0.0), ("output_v", 5.0), ("load_a", 0.3),
])
def test_rejects_efficiency_outside_run_conditions(condition, value):
    item = efficiency()
    conditions = {**item.conditions, condition: value}
    series = item.series
    if condition == series.axis:
        series = replace(series, points=(Point(value, 0.8, 0.1),))
    else:
        series = replace(series, fixed={**series.fixed, condition: value})
    with pytest.raises(ValueError, match="condition"):
        predict(example("garage-controller"), GarageSettings(voltage=12, load_ma=200).model_dump(),
                pulses(), [Input(series, conditions)])


def test_rejects_non_garage_circuit():
    design = example("garage-controller")
    design["components"][0]["value"] = "different"
    with pytest.raises(ValueError, match="circuit"):
        predict(design, GarageSettings().model_dump(), pulses(), [])


def test_rejects_unrelated_capacitor_bias():
    design = example("garage-controller")
    mpn = next(part["mpn"] for part in design["components"] if part["ref"] == "C25")
    item = Input(Series("capacitance_ratio", "C25", mpn, "ratio", "estimate", "test",
                        "bias_v", {"temperature_c": 25.0}, (Point(12.0, 0.8, 0.1),)),
                 {"bias_v": 12.0, "temperature_c": 25.0})
    with pytest.raises(ValueError, match="condition"):
        predict(design, GarageSettings().model_dump(), pulses(), [item])


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize(("ref", "bias", "aggregate"), [
    ("C19", 3.3, "output_c"), ("C27", 2.3, "feedforward_c"), ("C28", 3.3, "bank_c"),
])
def test_supervisor_bypass_and_feedback_bias(ref, bias, aggregate):
    design = example("garage-controller")
    mpn = next(part["mpn"] for part in design["components"] if part["ref"] == ref)
    item = Input(Series("capacitance_ratio", ref, mpn, "ratio", "estimate", "test",
                        "bias_v", {"temperature_c": 25.0}, (Point(bias, 0.7, 0.1),)),
                 {"bias_v": bias, "temperature_c": 25.0})
    result = predict(design, GarageSettings().model_dump(), pulses(), [item])
    nominal, low, high = [json.loads(run.parameters_json)[aggregate] for run in result.runs]
    assert low < nominal < high
    if ref == "C28":
        assert nominal == pytest.approx(220e-6 * 0.7)


def test_command_handover_uses_usb_input_bias():
    design = example("garage-controller")
    mpn = next(part["mpn"] for part in design["components"] if part["ref"] == "C20")
    item = Input(Series("capacitance_ratio", "C20", mpn, "ratio", "estimate", "test",
                        "bias_v", {"temperature_c": 25.0}, (Point(0.0, 0.8, 0.1),)),
                 {"bias_v": 0.0, "temperature_c": 25.0})
    with pytest.raises(ValueError, match="condition"):
        predict(design, GarageSettings(scenario="handover_command").model_dump(), pulses(), [item])


@pytest.mark.parametrize(("parameter", "ref", "mpn", "unit", "quantity", "fixed"), [
    ("gpio_r", "U1", "ESP32-MINI-1-N4", "ohm", "source_resistance",
     {"current_a": 0.04, "temperature_c": 25.0, "drive_strength": 0.0}),
    ("mux_hysteresis", "U3", "TPS2116DRLR", "V", "pr1_hysteresis", {"temperature_c": 25.0}),
])
def test_rejects_unrelated_supply(parameter, ref, mpn, unit, quantity, fixed):
    item = Input(Series(parameter, ref, mpn, unit, "estimate", "test", "supply_v", fixed,
                        (Point(12, 0.1, 0),), quantity=quantity), {**fixed, "supply_v": 12})
    with pytest.raises(ValueError, match="condition"):
        predict(example("garage-controller"), GarageSettings().model_dump(), pulses(), [item])


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_per_capacitor_aggregate_and_zero_hysteresis():
    design = example("garage-controller")
    capacitor = next(part for part in design["components"] if part["ref"] == "C10")
    cap = Input(Series("capacitance_ratio", "C10", capacitor["mpn"], "ratio", "estimate", "test",
                       "bias_v", {"temperature_c": 25.0}, (Point(12, 0.5, 0.1),)),
                {"bias_v": 12.0, "temperature_c": 25.0})
    mux = Input(Series("mux_hysteresis", "U3", "TPS2116DRLR", "V", "datasheet", "test",
                       "supply_v", {"temperature_c": 25.0}, (Point(3.3, 0, 0),),
                       quantity="pr1_hysteresis"),
                {"supply_v": 3.3, "temperature_c": 25.0})
    result = predict(design, GarageSettings(voltage=12).model_dump(), pulses(), [cap, mux])
    nominal, low, high = result.runs[:3]
    assert json.loads(low.parameters_json)["input_c"] < json.loads(nominal.parameters_json)["input_c"]
    assert json.loads(high.parameters_json)["input_c"] > json.loads(nominal.parameters_json)["input_c"]
    assert nominal.numerical_note and "0.004" in nominal.numerical_note
    assert json.loads(nominal.characterization_json)[1]["value"] == 0
    assert json.loads(nominal.characterization_json)[1]["series"]["quantity"] == "pr1_hysteresis"


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_below_floor_hysteresis_is_reported_and_keyword_is_not_supported():
    mux = Input(Series("mux_hysteresis", "U3", "TPS2116DRLR", "V", "estimate", "test",
                       "supply_v", {"temperature_c": 25}, (Point(3.3, 0.002, 0),),
                       quantity="pr1_hysteresis"), {"supply_v": 3.3, "temperature_c": 25})
    design, settings = example("garage-controller"), GarageSettings().model_dump()
    run = predict(design, settings, pulses(), [mux]).runs[0]
    assert json.loads(run.parameters_json)["mux_hysteresis"] == 0.004
    assert "0.002" in run.numerical_note and "0.004" in run.numerical_note
    with pytest.raises(TypeError):
        predict(design, settings, pulses(), [mux], hysteresis_floor_v=0.001)


# Joint study of the supply transfer

TRANSFER = GarageSettings(scenario="handover_command", voltage=12, load_ma=500)
GATE_TOLERANCE_V = 0.5e-3


def corner_values(corner):
    parameters = _parameters(example("garage-controller"), TRANSFER.model_dump(), corner)
    return {**{name: value for name, value in parameters.items() if name != "r"}, **parameters["r"]}


def test_joint_study_contains_every_corner_of_the_lab():
    parameters = transfer_problem(TRANSFER).plan.parameters
    studied = {parameter.id: parameter for parameter in parameters}
    nominal = corner_values("nominal")
    for corner in ("nominal", "low", "high"):
        for name, value in corner_values(corner).items():
            if name in studied:
                assert studied[name].low <= value <= studied[name].high
            else:
                assert value == nominal[name]
    assert {name: studied[name].nominal for name in studied} == {name: nominal[name] for name in studied}
    assert studied["mux_switchover"].high == 2 * PARTS["TPS2116"]["switchover_time"].typ


def test_joint_study_refuses_an_input_that_the_deck_ignores(monkeypatch):
    """Such an input would make the study look more thorough than it is."""
    idle = garage_sensitivity.Parameter(id="paint", unit="", nominal=1.0, low=0.5, high=2.0, provenance="assumption", source="test")
    monkeypatch.setattr(garage_sensitivity, "_typical_only", lambda: [idle])
    with pytest.raises(ValueError, match="paint changed nothing"):
        transfer_problem(TRANSFER)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_joint_study_repeats_the_known_worst_corner_of_the_transfer_gate(monkeypatch):
    """3.04705 V: 12 V, 500 mA, low corner and twice the switchover delay, see examples/garage-controller/simulation/transfer-gate.md."""
    monkeypatch.setattr(garage_model, "_TIMEOUT_S", garage_model._BUDGET_S)
    monkeypatch.setattr(garage_sensitivity, "_TIMEOUT_S", garage_model._BUDGET_S)
    problem = transfer_problem(TRANSFER)
    names = Space(problem.plan).vector(Space(problem.plan).nominal)
    vector = {name: corner_values("low")[name] for name in names}
    vector["mux_switchover"] *= 2
    metrics, findings, provenance = problem.evaluate(Case("low", vector))
    assert metrics["rail-lowest"] == pytest.approx(3.04705191, abs=GATE_TOLERANCE_V)
    assert not findings and provenance["solver"].startswith("ngspice-") and provenance["solver"].endswith(solver_build())

    finer, _, refined = problem.evaluate(Case("finer", {**vector, REFINEMENT: 4}))
    assert finer["rail-lowest"] == pytest.approx(metrics["rail-lowest"], abs=GATE_TOLERANCE_V)
    assert refined["compiled_sha256"] != provenance["compiled_sha256"]


def test_a_finer_garage_deck_changes_only_the_step_and_the_tolerance():
    deck, _ = netlist(example("garage-controller"), TRANSFER.model_dump(), pulses(), "low")
    changed = [(before, after) for before, after in zip(deck.splitlines(), _refined(deck, 4).splitlines(), strict=True)
               if before != after]
    assert [(before.split()[0], after.split()[0]) for before, after in changed] == [(".options", ".options"), ("tran", "tran")]
    assert "reltol=1e-06 " in changed[0][1] and changed[1][1].split()[4] == "0.000125"
    with pytest.raises(ValueError, match="one longest step"):
        _refined("* no transient", 4)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_a_stopped_controller_is_a_finding_even_if_the_rail_holds():
    """The supervisor threshold above the rail keeps the MCU in reset, although the rail stays within its limits."""
    metrics, findings, _ = solve_transfer(example("garage-controller"), TRANSFER.model_dump(),
                                          Case("reset", {"supervisor_v": 3.5}))
    assert metrics["rail-lowest"] > 3.0 and findings == ["the MCU stops during the command or the transfer"]


# Where the study at 12 V, 500 mA and 80 °C found the lowest rail. The inputs that are not named have no effect there.
AT_THEIR_LOWER_END = ("input_c", "uvlo_rise", "uvlo_fall", "reference", "inductance", "output_c", "mux_reference", "mux_c", "rail_c", "ldo_v", "ldo_c",
                      "bank_c", "sense_threshold", "gpio_r", "R1", "R10", "R12", "R14")
AT_THEIR_UPPER_END = ("mux_r", "bridge_current", "feed_r", "R11", "R13", "R15", "mux_switchover", "sense_assert")


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_the_worst_case_loses_most_of_its_margin_because_the_corners_count_the_reference_twice():
    """TI allows 1.5 %. The Lab's low corner takes it off twice."""
    problem = transfer_problem(GarageSettings(scenario="handover_command", voltage=12.0, load_ma=500.0, temperature_c=80.0))
    inputs = {item.id: item.low if item.id in AT_THEIR_LOWER_END else item.high if item.id in AT_THEIR_UPPER_END else item.nominal
              for item in problem.plan.parameters}
    assert inputs["reference"] == pytest.approx(0.985**2)
    lowest = {reference: problem.evaluate(Case("worst", inputs | {"reference": reference}))[0]["rail-lowest"] for reference in (0.985**2, 0.985)}
    assert lowest[0.985**2] == pytest.approx(3.0027, abs=2e-4)
    assert lowest[0.985] == pytest.approx(3.0473, abs=5e-4)
