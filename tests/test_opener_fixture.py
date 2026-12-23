"""Structural checks for opt-in exploratory opener simulations."""

import importlib.util
from pathlib import Path

import pytest

from tracecad.cli import example
from tracecad.sim.contracts import SimulationSpec

LOADER = Path(__file__).resolve().parents[1] / "examples/garage-controller/simulation/loader.py"


def test_opener_fixture_is_opt_in_and_has_actual_relays():
    assert "simulation_spec" not in example("garage-controller")
    assert LOADER.exists()
    module_spec = importlib.util.spec_from_file_location("opener_fixture", LOADER)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    design = module.load_design()
    spec = SimulationSpec.model_validate(design["simulation_spec"])
    assert all(spec.bindings[ref].model == "aqy212sx" for ref in ("K1", "K2", "K3"))
    assert all(spec.bindings[ref].digest for ref in ("K1", "K2", "K3"))
    assert set(spec.bindings) == {part["ref"] for part in design["components"]}
    assert len(design["components"]) == len(example("garage-controller")["components"])
    assert design["evidence"] == example("garage-controller")["evidence"]
    assert design["constraints"] == example("garage-controller")["constraints"]


def test_fixture_exposes_independent_commands_faults_and_supply_scenarios():
    module_spec = importlib.util.spec_from_file_location("opener_fixture", LOADER)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    spec = SimulationSpec.model_validate(module.load_design()["simulation_spec"])
    benches = {bench.id: bench for bench in spec.testbenches}
    assert {"door-command", "light-command", "lock-command", "relay-idle", "relay-interrupted",
            "relay-stuck", "input-reverse", "input-inrush", "startup", "usb-handover",
            "brownout", "slow-decay", "auto-reset"} <= benches.keys()
    for name in ("door-command", "light-command", "lock-command"):
        assert {p.observable for p in benches[name].probes if p.kind == "device_current"} >= {"led", "contact"}
    assert {fault for corner in benches["relay-stuck"].corners for fault in corner.faults.values()} >= {
        "led_open", "contact_open", "contact_short",
    }
    assert any(corner.variations for bench in benches.values() for corner in bench.corners)
    assert sum(max(1, len(bench.corners)) for bench in benches.values()) <= 32
    for name, duration in (("door", 0.25), ("light", 0.25), ("lock", 2.2)):
        bench = benches[f"{name}-command"]
        gpio = next(source for source in bench.sources if source.id == f"gpio-{name}")
        assert gpio.points[3][0] - gpio.points[2][0] == pytest.approx(duration, abs=2e-6)
        assert bench.step_s <= 50e-6
        assert any(assertion.metric == "longest_above" for assertion in bench.assertions)
        panel = next(source for source in bench.sources if source.id == f"panel-{name}")
        assert panel.return_net == f"{name.upper()}_B"
        assert any(load.net == panel.return_net and load.resistance_ohm == 1e9 for load in bench.loads)
    assert all(any(probe.kind == "device_current" and probe.observable == "contact"
                   for probe in bench.probes) for bench in benches.values())
    slow = benches["slow-decay"]
    accessory = next(source for source in slow.sources if source.id == "accessory")
    assert accessory.points[-2][0] - accessory.points[-3][0] == pytest.approx(0.6)
    assert any(load.net == "3V3" and load.resistance_ohm == pytest.approx(6.6) for load in slow.loads)
