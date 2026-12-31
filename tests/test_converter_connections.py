"""Step-down converters in other places of a circuit: raised, moving and shared nodes, for both forms."""

import copy
import shutil
from dataclasses import replace

import numpy as np
import pytest
from converter_designs import (
    GENERIC,
    HIGH_VOLTAGE,
    PROBES,
    REGULATOR,
    Converter,
    current,
    design,
    load_step,
    mean,
    raised_return,
    switching,
    waveforms,
)

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
FORMS = pytest.mark.parametrize("form", ["averaged", "switching"])


@pytest.fixture(scope="module")
def grounded_waveforms():
    return {}


@FORMS
@pytest.mark.parametrize("converter", [GENERIC, REGULATOR], ids=["12-1.8V", "24-5V"])
@pytest.mark.parametrize("volts", [0.25, 0.5, -0.5, 1.0, -12.0, 48.0])
def test_the_potential_of_the_return_does_not_matter(form, converter, volts, grounded_waveforms):
    period, load = converter.period, 0.5 * converter.rated_a
    bench = {"analysis": "tran", "duration_s": 150 * period, "probes": PROBES, "sources": [converter.supply()],
             "loads": [load_step(converter, load, 2 * load, 60 * period, 1.0)]}
    if form == "averaged":
        circuit = design(converter, {**bench, "step_s": period})
    else:
        circuit = design(switching(converter, load), {
            **bench, "step_s": period / 50, "initial_v": {"RAIL": converter.output_v}})
    key = (form, id(converter))
    if key not in grounded_waveforms:
        grounded_waveforms[key] = waveforms(circuit)
    grounded, raised = grounded_waveforms[key], waveforms(raised_return(circuit, volts))
    for name in ("output", "inductor"):
        moments = np.linspace(period, 149 * period, 400)
        expected, found = (np.interp(moments, wave["x"], wave[name]) for wave in (grounded, raised))
        scale = converter.output_v if name == "output" else converter.rated_a
        assert np.abs(found - expected).max() < 0.01 * scale


def inverting(converter: Converter, bench: dict) -> dict:
    """The same board with its positive output grounded and the input referred to it, so the return is the output."""
    circuit = design(converter, {"probes": PROBES, "sources": [{**converter.supply(), "return_net": "RAIL"}], **bench})
    return {**circuit, "simulation_spec": {**circuit["simulation_spec"], "ground": "RAIL"}}


@FORMS
def test_inverting_converter_drives_its_own_return_below_ground(form):
    """12 V to -12 V: the input adds to the output across the switches, so the duty cycle is one half."""
    output, load, period = HIGH_VOLTAGE.output_v, 0.5, HIGH_VOLTAGE.period
    vin = 12.0
    converter = replace(HIGH_VOLTAGE, vin=vin)
    duty = output / (vin + output)
    demand = {"net": "RAIL", "return_net": "RETURN", "id": "load", "resistance_ohm": output / load}
    negative = {"id": "negative", "kind": "voltage", "net": "RETURN"}
    bench = {"analysis": "tran", "loads": [demand], "probes": [*PROBES[2:], negative]}
    if form == "averaged":
        wave = waveforms(inverting(converter, {**bench, "duration_s": 600 * period, "step_s": period}))
    else:
        wave = waveforms(inverting(switching(converter, load / (1 - duty)), {
            **bench, "duration_s": 400 * period, "step_s": period / 50, "initial_v": {"RETURN": -output}}))
    end = wave["x"][-1]
    window = end - 40 * period, end
    assert mean(wave, "negative", *window) == pytest.approx(-output, rel=0.003)
    assert mean(wave, "inductor", *window) == pytest.approx(load / (1 - duty), rel=0.03)
    # Energy balance with a few percent of losses.
    assert load * output / (vin * mean(wave, "input", *window)) == pytest.approx(0.94, abs=0.04)


def with_second_converter(converter: Converter, bench: dict, *, separate: bool) -> dict:
    """Add a copy of the controller, either on the same switch node or with an inductor of its own."""
    circuit = design(converter, {"probes": PROBES, "sources": [converter.supply()], **bench})
    spec = circuit["simulation_spec"]
    copies = {"U4": "U5", "L9": "L10"} if separate else {"U4": "U5"}
    twins = [copy.deepcopy(part) for part in circuit["components"] if part["ref"] in copies]
    for part in twins:
        part["ref"] = copies[part["ref"]]
        if separate:
            part["pins"] = {pad: "PHASE2" if net == "PHASE" else net for pad, net in part["pins"].items()}
    spec = {**spec, "bindings": {**spec["bindings"], **{new: spec["bindings"][old] for old, new in copies.items()}}}
    corner = spec["testbenches"][0]["corners"][0]
    if separate:
        corner["variations"]["L10"] = corner["variations"]["L9"]
    return {"components": [*circuit["components"], *twins], "simulation_spec": spec}


def test_two_averaged_converters_cannot_share_an_inductor():
    bench = {"analysis": "op", "loads": [current(2.0)]}
    with pytest.raises(ValueError, match="INDUCTOR: U4: .*U5"):
        waveforms(with_second_converter(GENERIC, bench, separate=False))


def test_two_averaged_converters_may_share_an_output():
    second = {"id": "second", "kind": "device_current", "ref": "U5", "observable": "inductor"}
    bench = {"analysis": "op", "loads": [current(2.0)], "probes": [*PROBES, second]}
    point = {name: values[0] for name, values in waveforms(with_second_converter(GENERIC, bench, separate=True)).items()}
    assert point["output"] == pytest.approx(GENERIC.output_v, rel=0.01)
    assert point["inductor"] == pytest.approx(1.0, rel=0.01)
    assert point["second"] == pytest.approx(1.0, rel=0.01)
