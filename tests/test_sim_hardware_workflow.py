import shutil

import pytest
from lab_submit import submit

from tracecad.cli import example
from tracecad.sim import service, tools
from tracecad.store import Store


def relay_fixture():
    part = next(c for c in example("garage-controller")["components"] if c["ref"] == "K1")
    design = {"name": "relay", "layers": 2, "width": 100, "height": 100, "components": [part]}
    model, = tools.model_search("AQY212SX")
    spec = {
        "version": 1, "ground": "GND",
        "bindings": {"K1": {"model": model["id"], "pin_map": model["pin_map"]}},
        "requirements": {"release": "Contact must release after the input pulse"},
        "testbenches": [{
            "id": "pulse", "analysis": "tran", "duration_s": 0.02, "step_s": 1e-5,
            "sources": [
                {"id": "drive", "kind": "pulse", "net": "DOOR_LED", "resistance_ohm": 330,
                 "low": 0, "value": 3.3, "delay_s": 0.002, "rise_s": 1e-6, "fall_s": 1e-6,
                 "width_s": 0.01, "period_s": 0.03},
                {"id": "panel", "kind": "dc", "net": "DOOR_A", "return_net": "DOOR_B",
                 "value": 5, "resistance_ohm": 1000},
            ],
            "loads": [{"net": "DOOR_B", "resistance_ohm": 1e9}],
            "probes": [{"id": "button", "kind": "device_current", "ref": "K1", "observable": "contact"}],
            "assertions": [{"id": "open", "requirement": "release", "probe": "button",
                            "metric": "last", "maximum": 1e-6},
                           {"id": "closed", "requirement": "release", "probe": "button",
                            "metric": "longest_above", "threshold": 0.002, "minimum": 0.009, "maximum": 0.011}],
        }],
    }
    return design, spec


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_contact_short_persists_as_failed_assertion_across_revisions(tmp_path):
    store = Store(tmp_path)
    design, spec = relay_fixture()
    initial = store.save(design, None)["revision"]
    revision = tools.testbench_apply(store, "relay", initial, spec)["revision"]
    settings = {"bench": "pulse"}
    compiled = tools.compile_design(store, "relay", revision, settings)
    before = submit(store, "relay", revision, settings)
    assert before["status"] == "simulated", before["diagnostics"]
    assert before["compiled_sha256"] == compiled["compiled_sha256"]
    assert [c["status"] for c in before["checks"]] == ["pass", "pass"]
    assert before["checks"][0]["unit"] == "A"
    spec["testbenches"][0]["corners"] = [{"id": "nominal", "faults": {"K1": "contact_short"}}]
    with pytest.raises(RuntimeError, match="revision conflict"):
        tools.testbench_apply(store, "relay", initial, spec)
    revised = tools.testbench_apply(store, "relay", revision, spec)["revision"]
    after = submit(store, "relay", revised, settings)
    stored = tools.read_result(store, "relay", after["id"], revised)
    assert [c["status"] for c in stored["checks"]] == ["fail", "fail"]
    delta = tools.compare(store, "relay", before["id"], after["id"], revision, revised)
    assert not delta["same_waveform"]


def test_corner_resistance_cannot_bypass_power_probe_constraint():
    design, spec = relay_fixture()
    bench = spec["testbenches"][0]
    del bench["sources"][0]["resistance_ohm"]
    bench["corners"] = [{"id": "weak", "source_resistance_ohm": {"drive": 330}}]
    bench["probes"].append({"id": "p", "kind": "power", "source": "drive"})
    report = service.compile_report({**design, "simulation_spec": spec}, {})
    assert report["status"] == "unavailable"
    assert "power requires" in report["limitations"][0]


def test_open_contact_cannot_provide_a_reference_path():
    design, spec = relay_fixture()
    bench = spec["testbenches"][0]
    del bench["sources"][1]["return_net"]
    bench["loads"] = []
    bench["corners"] = [{"id": "broken", "faults": {"K1": "contact_open"}}]
    design["simulation_spec"] = spec
    assert "FLOATING" in service.compile_report(design, {})["limitations"][0]
    bench["loads"].append({"net": "DOOR_B", "resistance_ohm": 1e9})
    assert service.compile_report(design, {})["status"] == "compiled"


def test_timing_comparisons_distinguish_changed_edge_and_reference(tmp_path):
    design, spec = relay_fixture()
    timing = spec["testbenches"][0]["assertions"][1]
    timing.update(metric="delay", reference="button", reference_direction="rising", reference_threshold=0.001)
    store = Store(tmp_path)
    first = store.save({**design, "simulation_spec": spec}, None)["revision"]
    timing.update(reference_direction="falling", reference_threshold=0.003, direction="falling")
    second = store.save({**design, "simulation_spec": spec}, first)["revision"]
    record = {"settings": {"bench": "pulse"}, "checks": [{"name": "closed", "unit": "s", "value": 0.01}]}
    a, b = [tools._persist(store, "relay", rev, {**record, "revision": rev}) for rev in (first, second)]
    delta = tools.compare(store, "relay", a, b, first, second)
    assert not delta["measurement_deltas"]
    assert set(delta["changed_baselines"][0]["fields"]) == {"reference_direction", "reference_threshold", "direction"}
