"""Parameter checks and identity of the generic converter models; none of these tests needs a solver."""

import math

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
