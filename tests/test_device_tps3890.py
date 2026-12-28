"""TI SLVSD65A, adjustable DSE part. Timings refer to the external RESET pin."""

import shutil

import pytest
from power_transients_reference import circuit, part, run, voltage

from tracecad.sim import models, tools

MODEL = "tps389001dser"
PADS = {"sense": "1", "gnd": "2", "mr": "3", "vdd": "4", "ct": "5", "reset": "6"}
PACKAGE = {"mpn": "TPS389001DSER", "footprint": "Package_SON:WSON-6_1.5x1.5mm_P0.5mm",
           "pins": {"1": "VS", "2": "GND", "3": "VDD", "4": "VDD", "5": "CT", "6": "EN"}}
requires_ngspice = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")


def test_hosted_supervisor_has_the_adjustable_dse_pinout():
    for term in ("TPS3890", "supervisor", "TPS389001DSER"):
        assert any(item["id"] == MODEL for item in tools.model_search(term, hosted=True))
    manifest = tools.model_inspect(MODEL, hosted=True)
    assert manifest["pin_map"] == PADS
    assert not manifest["verified"] and not manifest["qualification_eligible"]
    binding = {"model": MODEL, "pin_map": PADS, "digest": manifest["digest"]}
    assert models.resolve(PACKAGE, binding)["mpn"] == "TPS389001DSER"
    with pytest.raises(ValueError, match="pin mapping"):
        models.resolve(PACKAGE, binding | {"pin_map": PADS | {"sense": "6", "reset": "1"}})
    with pytest.raises(ValueError, match="MPN"):
        models.resolve(PACKAGE | {"mpn": "TPS389033DSER"}, binding)


@pytest.mark.parametrize(("name", "value"), [
    ("threshold", 1.13), ("hysteresis", 0.009), ("ct_current", 1.4e-6), ("ct_threshold", 1.16),
    ("assertion_delay", 0), ("sink_resistance", 626),
])
def test_out_of_range_model_overrides_are_refused(name, value):
    with pytest.raises(ValueError, match=name):
        models.resolve(PACKAGE, {"model": MODEL, "pin_map": PADS, "parameters": {name: value}})


def _source(net, values):
    source = {"id": net.lower(), "net": net}
    if isinstance(values, list):
        return source | {"kind": "pwl", "value": values[0][1], "points": values}
    return source | {"kind": "dc", "value": values}


def _bench(*, supply=3.3, sense=1.3, mr=None, capacitor="4.7n", pull=3.3, parameters=None, **solver):
    sources = [_source("VDD", supply), _source("VS", sense), _source("PULL", pull)]
    if mr is not None:
        sources.append(_source("MR", mr))
    parts = {
        "U7": part(MODEL, parameters=parameters, sense="VS", gnd="GND", vdd="VDD",
                   mr="VDD" if mr is None else "MR", ct="CT", reset="EN"),
        "C1": part("capacitor", capacitor, p="CT", n="GND"),
        "R1": part("resistor", "10k", p="PULL", n="EN"),
    }
    probes = [voltage("EN"), voltage("CT"), {"id": "sink", "kind": "device_current", "ref": "U7", "observable": "sink"}]
    return circuit(parts, {"duration_s": 0.025, "step_s": 20e-6, "sources": sources, "probes": probes, "solver": solver})


@requires_ngspice
@pytest.mark.parametrize(("method", "reltol"), [("trap", 1e-3), ("gear", 1e-7), ("gear", 1e-3), ("trap", 1e-7)])
def test_cold_start_and_recovery_follow_the_external_capacitor(method, reltol):
    # Supply rises past 1.5 V at 0.5 ms. Later SENSE falls past 1.15 V, then stops inside
    # the hysteresis band for longer than a release delay before crossing 1.1566 V.
    sense = [[0, 1.3], [0.007, 1.3], [0.009, 1.0], [0.010, 1.154], [0.016, 1.154],
             [0.017, 1.164], [0.025, 1.164]]
    design = _bench(supply=[[0, 0], [0.0011, 3.3], [0.025, 3.3]], sense=sense, method=method, reltol=reltol)
    if method == "gear":
        design["components"].reverse()
    wave = run(design)
    assert wave.times[-1] == pytest.approx(0.025)
    assert wave.at("EN", 0.0004) < 0.1  # Below operating voltage but above POR.
    assert wave.crossing("EN", 1.5, after=0.0005) == pytest.approx(0.005877, abs=10e-6)
    assert wave.crossing("EN", 1.5, after=0.007) == pytest.approx(0.008018, abs=1e-6)
    assert wave.at("CT", 0.009) < 0.001
    assert wave.at("EN", 0.016) < 0.1
    assert wave.crossing("EN", 1.5, after=0.016) == pytest.approx(0.021313, abs=10e-6)


@requires_ngspice
@pytest.mark.parametrize("method", ["trap", "gear"])
def test_short_ct_delay_includes_the_fixed_delay_even_with_coarse_steps(method):
    # 47 pF takes 50.27 µs to charge. A 20 µs step must not swallow the 25 µs before it.
    sense = [[0, 0], [0.001, 0], [0.00100001, 1.3], [0.025, 1.3]]
    wave = run(_bench(sense=sense, capacitor="47p", method=method))
    assert wave.crossing("EN", 0.6) - 0.001 == pytest.approx(75.27e-6, abs=0.5e-6)


@requires_ngspice
@pytest.mark.parametrize(("cap", "overrides", "delay"), [
    ("1n", {}, 1.095e-3), ("4.7n", {}, 5.052e-3),
    ("4.7n", {"ct_current": 0.9e-6, "ct_threshold": 1.29}, 6.762e-3),
])
def test_manual_reset_discharges_ct_and_releases_to_the_pullup(cap, overrides, delay):
    mr = [[0, 3.3], [0.001, 3.3], [0.00100001, 0], [0.002, 0], [0.00200001, 3.3], [0.025, 3.3]]
    wave = run(_bench(mr=mr, capacitor=cap, parameters=overrides, pull=1.8))
    assert wave.at("EN", 0) == pytest.approx(1.8, abs=0.001)
    assert wave.at("EN", 0.001001) < 0.1
    assert wave.at("sink", 0.0015) == pytest.approx(178e-6, rel=0.02)
    assert wave.at("CT", 0.0015) < 0.001
    assert wave.crossing("EN", 0.9, after=0.002) - 0.002 == pytest.approx(delay, abs=5e-6)
    assert wave.at("EN", 0.010) == pytest.approx(1.8, abs=0.001)
    assert abs(wave.at("sink", 0.010)) < 250e-9
