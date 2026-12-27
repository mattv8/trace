"""Structural checks for opt-in exploratory garage example simulations."""

import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tracecad.cli import example
from tracecad.sim import models
from tracecad.sim.compiler import compile_circuit
from tracecad.sim.contracts import SimulationSpec
from tracecad.sim.devices import versions

LOADER = Path(__file__).resolve().parents[1] / "examples/garage-controller/simulation/loader.py"
# SHA-256 over the 42 circuits behind the results recorded with the earlier device models.
RECORDED_CIRCUITS = "2c1a2329448d0f425a040678549f556df47ba0e7316fe57115cb5faaee7f29d3"
LATER_BENCHES = {"weak-start", "idle-decay", "accessory-insertion", "usb-retention", "powered-bridge"}


@pytest.fixture(scope="module")
def loader():
    module_spec = importlib.util.spec_from_file_location("opener_fixture", LOADER)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    return module


def _digests(design: dict) -> dict[str, str]:
    return {ref: binding["digest"] for ref, binding in design["simulation_spec"]["bindings"].items()}


def test_fixture_uses_current_devices_unless_a_release_is_named(loader):
    current, earlier = _digests(loader.load_design()), _digests(loader.load_design(loader.EARLIER_MODELS))
    assert all(current[ref] == models.inspect(kind)["digest"] for ref, kind in loader.DEVICE_MODELS.items())
    changed = {ref for ref in current if current[ref] != earlier[ref]}
    assert changed == {ref for ref, kind in loader.DEVICE_MODELS.items() if kind in loader.EARLIER_MODELS}
    for ref in changed:
        kind = loader.DEVICE_MODELS[ref]
        assert earlier[ref] == versions(kind)[loader.EARLIER_MODELS[kind]]["digest"]


@pytest.mark.parametrize("releases", [{"tvs": "1"}, {"fuse0466": "1", "ferrite": "1"}])
def test_a_release_of_a_model_that_the_fixture_does_not_use_is_refused(loader, releases):
    """It would change nothing, and the caller would read the results as those of the named release."""
    with pytest.raises(ValueError, match="fixture has no (tvs|ferrite)"):
        loader.load_design(releases)


@pytest.mark.parametrize("script", ["loader.py", "stress.py"])
def test_the_command_line_refuses_a_model_that_the_fixture_does_not_use(script):
    command = [sys.executable, str(LOADER.with_name(script)), "--model", "tvs=1"]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 2
    assert "fixture has no tvs" in result.stderr


def test_the_recorded_step_follows_the_devices_and_not_the_wording_of_the_request(loader):
    """The recorded circuits hold a relay in 50 us steps. Naming a release that is bound anyway keeps them."""
    def step(releases):
        benches = loader.load_design(releases)["simulation_spec"]["testbenches"]
        return next(bench["step_s"] for bench in benches if bench["id"] == "lock-command")

    assert step(loader.EARLIER_MODELS) == step({**loader.EARLIER_MODELS, "ss110": "1"}) == 5e-5
    assert step(None) == step({"fuse0466": "1"}) == step({"aqy212sx": "1"}) == 2e-4


@pytest.mark.parametrize("kind", ["lmr36510a", "tps2116", "fuse0466", "smaj33a", "aqy212sx", "tlv803ea29", "tps3808g01"])
def test_one_device_can_go_back_to_its_release_alone(loader, kind):
    current = _digests(loader.load_design())
    alone = _digests(loader.load_design({kind: loader.EARLIER_MODELS[kind]}))
    assert {loader.DEVICE_MODELS[ref] for ref in current if current[ref] != alone[ref]} == {kind}


def test_earlier_releases_rebuild_the_recorded_circuits(loader, monkeypatch):
    monkeypatch.syspath_prepend(str(LOADER.parent))
    stress = importlib.import_module("stress")
    circuits = hashlib.sha256()
    for design in (loader.load_design(loader.EARLIER_MODELS), stress.load_design(loader.EARLIER_MODELS)):
        next(part for part in design["components"] if part["ref"] == "R15")["value"] = "51k"  # The board of these results.
        for bench in design["simulation_spec"]["testbenches"]:
            if bench["id"] not in LATER_BENCHES:
                for corner in bench["corners"]:
                    circuits.update(compile_circuit(design, bench, corner)["deck"].encode())
    assert circuits.hexdigest() == RECORDED_CIRCUITS


def test_a_release_name_never_stands_for_another_version(loader, monkeypatch):
    """The current version may be named. An older one without a pinned digest must not silently mean the current one."""
    assert loader.model_digest("fuse0466", {"fuse0466": "2"}) == models.inspect("fuse0466")["digest"]
    monkeypatch.setattr(loader, "versions", lambda kind: {"1": {}, "2": {}})
    with pytest.raises(KeyError):
        loader.model_digest("fuse0466", {"fuse0466": "1"})


def test_the_heat_check_of_the_fuse_joins_the_older_i2t_check(loader):
    """A fixed resistor can only be screened by its I2t. The thermal model adds its own answer and hides nothing."""
    def fuse_checks(releases):
        spec = loader.load_design(releases)["simulation_spec"]
        bench = next(bench for bench in spec["testbenches"] if bench["id"] == "slow-decay")
        return {item["id"]: (item["metric"], item.get("maximum")) for item in bench["assertions"] if item["id"].startswith("fuse")}

    assert fuse_checks({"fuse0466": "1"}) == {"fuse-i2t": ("i2t", 0.0276)}
    assert fuse_checks(None) == {"fuse-i2t": ("i2t", 0.0276), "fuse-margin": ("max", pytest.approx(0.14))}


@pytest.mark.parametrize("script", ["loader.py", "stress.py"])
def test_command_line_builds_the_earlier_fixture(loader, script):
    command = [sys.executable, str(LOADER.with_name(script)), "--model", "tps2116=2"]
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    digest = json.loads(result.stdout)["simulation_spec"]["bindings"]["U3"]["digest"]
    assert digest == versions("tps2116")["2"]["digest"]
    refused = subprocess.run([*command[:-1], "tps2116=9"], capture_output=True, text=True, check=False)
    assert refused.returncode
    assert "tps2116" in refused.stderr


def test_garage_example_fixture_is_opt_in_and_has_actual_relays(loader):
    assert "simulation_spec" not in example("garage-controller")
    design = loader.load_design()
    spec = SimulationSpec.model_validate(design["simulation_spec"])
    assert all(spec.bindings[ref].model == "aqy212sx" for ref in ("K1", "K2", "K3"))
    assert all(spec.bindings[ref].digest for ref in ("K1", "K2", "K3"))
    assert set(spec.bindings) == {part["ref"] for part in design["components"]}
    assert len(design["components"]) == len(example("garage-controller")["components"])
    assert design["evidence"] == example("garage-controller")["evidence"]
    assert design["constraints"] == example("garage-controller")["constraints"]


def test_fixture_exposes_independent_commands_faults_and_supply_scenarios(loader):
    spec = SimulationSpec.model_validate(loader.load_design()["simulation_spec"])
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
    # The long command allows 3 ms of error. A separate test compares its duration at 200 and 100 µs steps to within 5 µs.
    for name, duration, step in (("door", 0.25, 50e-6), ("light", 0.25, 50e-6), ("lock", 2.2, 200e-6)):
        bench = benches[f"{name}-command"]
        gpio = next(source for source in bench.sources if source.id == f"gpio-{name}")
        assert gpio.points[3][0] - gpio.points[2][0] == pytest.approx(duration, abs=2e-6)
        assert bench.step_s <= step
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
