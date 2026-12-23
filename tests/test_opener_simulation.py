"""Simulation outcomes are exploratory; they do not validate hardware."""

import importlib.util
import math
import shutil
from copy import deepcopy
from pathlib import Path

import pytest

from tracecad.sim import service
from tracecad.sim.compiler import compile_circuit
from tracecad.sim.connectivity import resolve_elements

LOADER = Path(__file__).resolve().parents[1] / "examples/garage-controller/simulation/loader.py"
pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")


@pytest.fixture(scope="module")
def loader():
    spec = importlib.util.spec_from_file_location("opener_simulation", LOADER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def design(loader):
    return loader.load_design()


def run(design, bench, corner="nominal"):
    result = service.run(design, {"bench": bench, "corner": corner})
    assert result["status"] == "simulated", result
    assert result["engine"] == "ngspice"
    return result


def test_usb_sense_shunt_uses_package_pin_mapping(loader, original_garage):
    components = [*original_garage["components"],
                  {"ref": "Q3", "pins": {"1": "USB_3V3", "2": "GND", "3": "SENSE_SHUNT"}}]
    binding = loader.bindings(components)["Q3"]
    assert binding["model"] == "nmos"
    assert binding["pin_map"] == {"d": "3", "g": "1", "s": "2"}
    assert binding["parameters"] == {"vto": 0.75, "kp": 1.36}


@pytest.mark.parametrize(("corner_id", "expected_uf"), [
    ("nominal", [88, 53, 88, 88]), ("derated", [70.4, 42.4, 70.4, 70.4]),
])
def test_handover_resolves_effective_storage_capacitance(design, corner_id, expected_uf):
    spec = design["simulation_spec"]
    bench = next(item for item in spec["testbenches"] if item["id"] == "usb-handover")
    corner = next(item for item in bench["corners"] if item["id"] == corner_id)
    parts = {part.ref: part for part in resolve_elements(design, corner)}
    assert [parts[ref].parameters["value"] * 1e6 for ref in ("C16", "C17", "C25", "C28")] == pytest.approx(expected_uf)


def test_buck_senses_output_with_varied_precision_divider(design):
    spec = design["simulation_spec"]
    bench = next(item for item in spec["testbenches"] if item["id"] == "input-inrush")
    corner = next(item for item in bench["corners"] if item["id"] == "derated")
    parts = {part.ref: part for part in resolve_elements(design, corner)}
    assert parts["R10"].parameters["value"] == pytest.approx(99900)
    assert parts["R11"].parameters["value"] == pytest.approx(42242.2)
    compiled = compile_circuit(design, bench, corner)
    control = next(line for line in compiled["deck"].splitlines() if line.startswith("bbuckswi"))
    assert f"v({compiled['nodes']['BUCK_3V3']},0)" in control


def test_accessory_supervisor_controls_real_mux_priority_during_startup(design):
    circuit = deepcopy(design)
    bench = next(item for item in circuit["simulation_spec"]["testbenches"] if item["id"] == "input-inrush")
    bench["probes"].append({"id": "priority", "kind": "voltage", "net": "MUX_PR1"})
    result = run(circuit, "input-inrush")
    values = next(trace["values"] for trace in result["traces"] if trace["name"] == "priority")
    before = min(range(len(result["x"])), key=lambda i: abs(result["x"][i] - 0.01))
    settled = min(range(len(result["x"])), key=lambda i: abs(result["x"][i] - 0.1))
    assert values[before] < 0.1
    assert values[settled] > 1.0


def test_original_priority_topology_still_exposes_handover_dropout(design, loader, original_garage):
    circuit = deepcopy(original_garage)
    circuit["simulation_spec"] = deepcopy(design["simulation_spec"])
    circuit["simulation_spec"]["bindings"] = loader.bindings(circuit["components"])
    for bench in circuit["simulation_spec"]["testbenches"]:
        for corner in bench["corners"]:
            for ref in ("C16", "C17", "C25", "C28"):
                corner["variations"].pop(ref, None)
    checks = {item["name"]: item for item in run(circuit, "usb-handover")["checks"]}
    assert checks["handover-minimum"]["status"] == "fail"


@pytest.mark.parametrize("channel", ["door", "light", "lock"])
@pytest.mark.parametrize("corner", ["nominal", "weak-drive", "strong-drive"])
def test_individual_commands_drive_and_release_contact(design, channel, corner):
    result = run(design, f"{channel}-command", corner)
    assert all(check["status"] == "pass" for check in result["checks"]), result["checks"]


@pytest.mark.parametrize("bench", ["relay-idle", "relay-interrupted"])
def test_idle_and_interrupted_commands(design, bench):
    result = run(design, bench)
    assert all(check["status"] == "pass" for check in result["checks"]), result["checks"]


@pytest.mark.parametrize("corner", ["nominal", "led-open", "contact-open", "contact-short"])
def test_stuck_faults_are_simulated_without_claiming_a_safe_closure(design, corner):
    result = run(design, "relay-stuck", corner)
    assert result["checks"]
    assert result["checks"][0]["status"] in {"pass", "fail"}, result
    if corner in {"nominal", "contact-short"}:
        assert result["checks"][0]["status"] == "fail", result
    else:
        assert result["checks"][0]["status"] == "pass", result


@pytest.mark.parametrize("bench", [
    "input-reverse", "input-inrush", "startup", "usb-handover", "brownout", "slow-decay",
])
@pytest.mark.parametrize("corner", ["nominal", "derated"])
def test_power_transients_report_real_checks_without_assuming_success(design, bench, corner):
    result = run(design, bench, corner)
    assert result["checks"]
    assert all(check["status"] in {"pass", "fail"} for check in result["checks"]), result["checks"]
    checks = {check["name"]: check for check in result["checks"]}
    for channel in ("door", "light", "lock"):
        assert checks[f"{channel}-idle"]["status"] == "pass"
    if bench in {"startup", "input-inrush"}:
        assert checks["nominal-rail"]["status"] == "pass", checks["nominal-rail"]
    if bench == "input-reverse":
        assert checks["reverse-protection"]["status"] == "pass"
    if bench == "slow-decay":
        assert checks["below-minimum-enabled"]["status"] == "pass", checks["below-minimum-enabled"]
    if bench in {"slow-decay", "brownout"}:
        for check_id in ("rail-before-cutoff", "rail-off", "reset-asserted"):
            assert checks[check_id]["status"] == "pass", checks[check_id]
    if bench == "usb-handover":
        assert checks["handover-minimum"]["status"] == "pass", checks["handover-minimum"]
        for check_id in ("handover-before", "handover-after", "usb-present", "buck-before"):
            assert checks[check_id]["status"] == "pass", checks
        # Stored charge remains on the unloaded buck after the mux transfers.
        assert checks["buck-after"]["status"] == "fail"
    assert all(math.isfinite(value) for trace in result["traces"] for value in trace["values"])


@pytest.mark.parametrize("corner", ["idle", "both-low", "boot-select", "reset-request"])
def test_auto_reset_observes_both_enable_and_boot(design, corner):
    bench = "auto-reset" if corner == "idle" else f"auto-reset-{corner}"
    result = run(design, bench)
    assert all(check["status"] in {"pass", "fail"} for check in result["checks"]), result["checks"]
    assert all(check["status"] == "pass" for check in result["checks"]
               if check["name"] in {"en-level", "boot-level"}), result["checks"]
    values = {trace["name"]: trace["values"][-1] for trace in result["traces"]}
    assert values["en"] < 0.6 if corner == "reset-request" else values["en"] > 2.475
    if corner == "boot-select":
        assert values["boot"] < 0.6
    else:
        assert values["boot"] > 2.475


@pytest.mark.parametrize("inductor_count", [0, 1, 2])
def test_buck_compiler_uses_only_unambiguous_switch_inductor(design, inductor_count):
    circuit = deepcopy(design)
    spec = circuit["simulation_spec"]
    inductor = next(part for part in circuit["components"] if part["ref"] == "L1")
    if inductor_count == 0:
        circuit["components"].remove(inductor)
        del spec["bindings"]["L1"]
    elif inductor_count == 2:
        circuit["components"].append({**inductor, "ref": "L2"})
        spec["bindings"]["L2"] = spec["bindings"]["L1"]
    bench = next(item for item in spec["testbenches"] if item["id"] == "input-inrush")
    compiled = compile_circuit(circuit, bench, {})
    # The generated switch-voltage law must read the resolved post-inductor node.
    control = next(line for line in compiled["deck"].splitlines() if line.startswith("bbuckswi"))
    output = f"v({compiled['nodes']['BUCK_3V3']},0)"
    fallback = f"v({compiled['nodes']['BUCK_FB']},0)"
    assert (output in control) == (inductor_count == 1)
    assert (fallback in control) == (inductor_count != 1)
