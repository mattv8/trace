"""Saved hosted benches for an adjustable supervisor on a 3.3 V rail."""

import shutil

import pytest
from lab_submit import submit

from tracecad import lab_results
from tracecad.sim import tools
from tracecad.store import Store

MODEL = "tps389001dser"
DURATION = 0.1
NETS = {"gnd": "GND", "vdd": "RAIL", "mr": "RAIL", "sense": "SENSE", "ct": "CT", "reset": "EN"}
STIMULI = {
    "brownout": [[0, 3.3], [0.02, 3.3], [0.04, 2.6], [0.05, 2.6], [0.051, 3.3], [DURATION, 3.3]],
    "handoff": [[0, 3.3], [0.02, 3.3], [0.03, 2.6], [0.031, 3.3],
                [0.05, 3.3], [0.06, 2.6], [0.061, 3.3], [DURATION, 3.3]],
}


def saved_bench(store, stimulus, upper):
    matches = tools.model_search("TPS389001DSER", hosted=True)
    manifest = tools.model_inspect(MODEL, hosted=True)
    assert manifest in matches
    components = [
        {"ref": "U7", "value": manifest["mpn"], "mpn": manifest["mpn"], "footprint": manifest["footprint"],
         "pins": {pad: NETS[terminal] for terminal, pad in manifest["pin_map"].items()}},
        {"ref": "R1", "value": upper, "pins": {"1": "RAIL", "2": "SENSE"}},
        {"ref": "R2", "value": "100k", "pins": {"1": "SENSE", "2": "GND"}},
        {"ref": "R3", "value": "47k", "pins": {"1": "RAIL", "2": "EN"}},
        {"ref": "C1", "value": "4.7n", "pins": {"1": "CT", "2": "GND"}},
    ]
    for index, component in enumerate(components):
        component.update(x=20 + 10 * index, y=20)
        if component["ref"] != "U7":
            prefix = "Capacitor_SMD:C" if component["ref"] == "C1" else "Resistor_SMD:R"
            component["footprint"] = f"{prefix}_0603_1608Metric"
    bindings = {"U7": {"model": MODEL, "pin_map": manifest["pin_map"], "digest": manifest["digest"]}}
    for ref in ("R1", "R2", "R3", "C1"):
        bindings[ref] = {"model": "capacitor" if ref == "C1" else "resistor", "pin_map": {"p": "1", "n": "2"}}
    bench = {
        "id": stimulus, "analysis": "tran", "duration_s": DURATION, "step_s": 1e-5,
        "sources": [{"id": "supply", "kind": "pwl", "net": "RAIL", "value": 3.3, "points": STIMULI[stimulus]}],
        "probes": [{"id": "rail", "kind": "voltage", "net": "RAIL"},
                   {"id": "en", "kind": "voltage", "net": "EN"}],
        "assertions": [{"id": "overlap", "requirement": "reset", "probe": "rail",
                        "metric": "below_while_enabled", "threshold": 3.0, "reference": "en",
                        "reference_threshold": 0.6, "maximum": 0.001}],
    }
    if stimulus == "handoff":
        for name, start, stop in (("first", 0.02, 0.04), ("second", 0.05, 0.07)):
            bench["assertions"].append({**bench["assertions"][0], "id": name, "start": start, "stop": stop})
    spec = {"version": 1, "ground": "GND", "bindings": bindings,
            "requirements": {"reset": "Limit time below 3 V while enabled"}, "testbenches": [bench]}
    revision = store.save({"name": "supervisor", "layers": 2, "width": 100, "height": 100,
                           "components": components}, None)["revision"]
    bound = tools.model_bind(store, "supervisor", revision, "U7", bindings["U7"], hosted=True)
    revision = tools.testbench_apply(store, "supervisor", bound["revision"], spec, hosted=True)["revision"]
    return revision


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("stimulus", ["brownout", "handoff"])
@pytest.mark.parametrize(("upper", "expected"), [("170k", "pass"), ("157k", "fail")])
def test_hosted_saved_bench_judges_rail_while_enabled(tmp_path, stimulus, upper, expected):
    store = Store(tmp_path)
    revision = saved_bench(store, stimulus, upper)
    settings = {"bench": stimulus}
    compiled = tools.compile_design(store, "supervisor", revision, settings, hosted=True)
    assert compiled["status"] == "compiled", compiled
    result = submit(store, "supervisor", revision, settings, hosted=True)
    assert result["status"] == "simulated", result
    assert result["compiled_sha256"] == compiled["compiled_sha256"]
    stored = tools.read_result(store, "supervisor", result["id"], revision, hosted=True)
    checks = {check["name"]: check for check in stored["checks"]}
    check = checks["overlap"]
    assert check["status"] == expected
    assert check["unit"] == "s"
    if expected == "pass":
        assert 0 <= check["value"] < 0.001
    else:
        assert 0.00127 < check["value"] < 0.00133
        if stimulus == "handoff":
            for name in ("first", "second"):
                assert checks[name]["status"] == "pass"
                assert 0.00063 < checks[name]["value"] < 0.00067

    [saved] = lab_results.list_results(store, "supervisor")
    wave = lab_results.get_result(store, "supervisor", saved["id"])["report"]
    assert wave["waveform_sha256"] == result["waveform_sha256"]
    assert wave["x"][0] == pytest.approx(0, abs=1e-12)
    assert wave["x"][-1] == pytest.approx(DURATION, abs=1e-9)
    en = next(trace["values"] for trace in wave["traces"] if trace["name"] == "en")
    assert min(en) < 0.6
    assert max(en) > 2.5
