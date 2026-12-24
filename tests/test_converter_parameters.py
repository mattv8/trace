"""Parameter checks and identity of the generic converter models; none of these tests needs a solver."""

import math
import random

import pytest

from tracecad.sim import models
from tracecad.sim.connectivity import Element
from tracecad.sim.devices import DEVICES, buck_controller

FORMS = ("buck_averaged", "buck_switching", "lmr36510a_switching")


@pytest.mark.parametrize("parameters", [
    {"unknown": 1.0}, {"reference": True}, {"reference": math.nan}, {"reference": math.inf}, {"reference": 0},
    {"switching_frequency": 1e9}, {"forced_pwm": 0.5}, {"dead_time": -1e-9},
])
def test_values_outside_the_supported_range_are_refused(parameters):
    for form in FORMS:
        with pytest.raises(ValueError, match="invalid converter parameter"):
            DEVICES[form].validate(parameters)


@pytest.mark.parametrize("parameters", [
    {"uvlo_falling": 5.0}, {"enable_falling": 1.3}, {"minimum_peak": 7.0}, {"valley_limit": 6.5}, {"zero_cross": 0.7},
    {"dead_time": 90e-9}, {"minimum_on": 20e-6 / 2}, {"short_circuit_voltage": 0.9},
])
def test_contradicting_values_are_refused(parameters):
    with pytest.raises(ValueError, match="must be below"):
        buck_controller.validate(parameters)


def test_the_shortest_pulse_must_fit_in_one_period():
    with pytest.raises(ValueError, match="fit in one period"):
        buck_controller.validate({"switching_frequency": 5e6, "minimum_on": 120e-9, "minimum_off": 100e-9})


def test_the_diode_must_hand_over_within_the_minimum_off_time():
    with pytest.raises(ValueError, match="fit in the minimum off-time"):
        buck_controller.validate({"overlap_time": 85e-9})


@pytest.mark.parametrize("name", ["minimum_on", "minimum_off"])
def test_the_switching_form_refuses_times_that_it_cannot_resolve(name):
    nodes = tuple(str(number) for number in range(5))
    short = {name: 14e-9, "dead_time": 2e-9, "overlap_time": 2e-9}
    with pytest.raises(ValueError, match=f"cannot time a converter {name} below 15 ns"):
        DEVICES["buck_switching"].emit(Element("U1", "buck_switching", nodes, short, {}), 0, None)


def test_the_two_stages_of_the_amplifier_respond_as_the_declared_network():
    """The declared one is a resistor and a capacitor in series, beside the roll-off capacitor and the output resistance."""
    source = random.Random(3)
    for _ in range(200):
        p = {"amplifier_resistance": 10**source.uniform(4, 9), "compensation_resistance": 10**source.uniform(2, 7),
             "compensation_capacitance": 10**source.uniform(-12, -7), "compensation_hf_capacitance": 10**source.uniform(-14, -8)}
        resistance, capacitance, rolloff = buck_controller._two_stages(p)
        assert min(resistance, capacitance, rolloff) > 0
        for exponent in range(9):
            s = 2j * math.pi * 10**exponent
            declared = 1 / (1 / p["amplifier_resistance"] + s * p["compensation_hf_capacitance"]
                            + 1 / (p["compensation_resistance"] + 1 / (s * p["compensation_capacitance"])))
            first = 1 / (1 / p["amplifier_resistance"] + 1 / (resistance + 1 / (s * capacitance)))
            assert first / (1 + s * rolloff) == pytest.approx(declared, rel=1e-6)


def test_no_capacitor_sits_on_the_clamped_output_of_the_amplifier():
    """The trapezoidal rule would swing it from end to end at every large step, and the current limit with it."""
    inductor = Element("L1", "inductor", ("4", "5"), {"value": 1e-5}, {})
    lines = DEVICES["buck_averaged"].emit(Element("U1", "buck_averaged", ("1", "0", "2", "3", "4"), {}, {}), 0, None, inductor=inductor)
    assert any(line.startswith("bbuckampz0 ") for line in lines)
    assert [line for line in lines if line.startswith("c") and "buckampz0" in line.split()[1:3]] == []


def test_generic_forms_share_terminals_parameters_and_claim_no_product():
    averaged, switching = (models.inspect(name) for name in ("buck_averaged", "buck_switching"))
    assert averaged["terminals"] == switching["terminals"] == ["vin", "gnd", "en", "fb", "sw"]
    assert set(switching["parameters"]) - set(averaged["parameters"]) == {"initial_load"}
    for manifest in (averaged, switching):
        assert manifest["mpn"] == manifest["manufacturer"] == manifest["footprint"] == ""
        assert manifest["pin_map"] == {}
        assert manifest["characterization"] == {"part": None, "facts": {}, "assumptions": {}}
        assert not manifest["verified"]
        assert not manifest["qualification_eligible"]


@pytest.mark.parametrize("form", FORMS)
def test_faults_are_refused(form):
    nodes = tuple(str(number) for number in range(len(DEVICES[form].TERMINALS)))
    with pytest.raises(ValueError, match="unsupported"):
        DEVICES[form].emit(Element("U1", form, nodes, {}, {}), 0, "open")
