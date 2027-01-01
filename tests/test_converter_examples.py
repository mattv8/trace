"""The packaged converter examples, exactly as a user runs them."""

import json
import shutil
from itertools import product
from pathlib import Path

import numpy as np
import pytest

from tracecad.sim import bench as bench_judge
from tracecad.sim import service
from tracecad.sim.devices import buck_controller, buck_loop, versions

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
EXAMPLES = Path(__file__).resolve().parents[1] / "examples/converters"
CONVERTERS = ("lmr36510a-5v", "step-down-1v8")


def load(name: str) -> dict:
    return json.loads((EXAMPLES / f"{name}.json").read_text())


def runs() -> list:
    return [pytest.param(name, bench["id"], corner["id"], id=f"{name}-{bench['id']}-{corner['id']}")
            for path in sorted(EXAMPLES.glob("*.json")) for name in [path.stem]
            for bench in load(name)["simulation_spec"]["testbenches"]
            for corner in (bench.get("corners") or [{"id": "nominal"}])]


@pytest.mark.parametrize("name", sorted(path.stem for path in EXAMPLES.glob("*.json")))
def test_every_bench_would_notice_a_converter_that_never_starts(name):
    """A dead output has no ripple and no overshoot, so one check of each bench asks for at least something."""
    for bench in load(name)["simulation_spec"]["testbenches"]:
        assert any(check.get("minimum", 0) > 0 for check in bench["assertions"]), bench["id"]
        if bench["id"] == "start-up":
            wave = {"x": [0.0, 1.0], "traces": [{"name": probe["id"], "values": [0.0, 0.0]}
                                                   for probe in bench["probes"]]}
            checks = bench_judge.evaluate(bench, wave, [])
            assert any(check["name"] == "regulated" and check["status"] == "fail" for check in checks)


@pytest.mark.parametrize(("name", "bench", "corner"), runs())
def test_every_bench_runs_and_meets_its_targets(name, bench, corner):
    design = load(name)
    declared = next(item for item in design["simulation_spec"]["testbenches"] if item["id"] == bench)
    names = [check["id"] for check in declared["assertions"]]
    assert names
    result = service.run(design, {"bench": bench, "corner": corner})
    assert result["status"] == "simulated", result["limitations"]
    assert not result["coverage"]["missing"]
    # These corners have too little input voltage on purpose.
    expected = "fail" if corner in ("dropout", "undervoltage") else "pass"
    assert len(result["checks"]) == len(names)
    assert {check["name"] for check in result["checks"]} == set(names)
    assert {check["name"]: check["status"] for check in result["checks"]} == {
        check: expected for check in names}


@pytest.mark.parametrize("name", CONVERTERS)
def test_both_forms_describe_the_same_board(name):
    averaged, switching = load(name), load(f"{name}-switching")
    assert averaged["components"] == switching["components"]
    bindings = [design["simulation_spec"]["bindings"] for design in (averaged, switching)]
    changed = {ref for ref in bindings[0] if bindings[0][ref] != bindings[1][ref]}
    assert len(changed) == 1
    first, second = (dict(binding[ref]) for binding, ref in product(bindings, changed))
    assert first.pop("model").removesuffix("_averaged") == second.pop("model").removesuffix("_switching")
    started = {key: value for key, value in second.pop("parameters").items() if key != "initial_load"}
    assert (first.pop("parameters", {}), first) == (started, second)


def test_the_invented_controller_shows_every_value_a_user_has_to_replace():
    declared = load("step-down-1v8")["simulation_spec"]["bindings"]["U7"]["parameters"]
    assert set(buck_controller.DEFAULTS) - set(declared) == {"forced_pwm", "short_circuit_voltage", "hiccup_delay", "hiccup_on", "hiccup_off"}


@pytest.mark.parametrize("name", CONVERTERS)
def test_loop_response_agrees_between_both_forms(name):
    swept = buck_loop.measure(load(name), {"bench": "loop-response", "corner": "full-load"}, "inject")
    injected = buck_loop.measure(load(f"{name}-switching"), {"bench": "loop-injection"}, "inject")
    frequency = injected.frequency_hz[0]
    expected = np.interp(frequency, swept.frequency_hz, np.array(swept.gain))
    ratio = injected.gain[0] / expected
    assert abs(ratio) == pytest.approx(1, abs=0.04)
    assert abs(np.degrees(np.angle(ratio))) < 3
    found = swept.margins()
    assert 1e4 < found.crossover_hz < 4e4
    assert found.phase_deg > 45


def test_a_pinned_version_offers_only_its_own_observables():
    design = load("lmr36510a-5v")
    design["simulation_spec"]["bindings"]["U1"]["digest"] = versions("lmr36510a")["2"]["digest"]
    with pytest.raises(ValueError, match="unknown device current observable"):
        service.solve(design, {"bench": "load-step"})


def test_loop_measurement_needs_an_injection_source():
    design = load("lmr36510a-5v")
    for settings, source in (({"bench": "loop-response"}, "supply-2"), ({"bench": "operating-point"}, "supply"),
                             ({"bench": "load-step"}, "supply"), ({"bench": "missing"}, "inject")):
        with pytest.raises(ValueError, match="INJECTION"):
            buck_loop.measure(design, settings, source)
