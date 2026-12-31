"""Simulation outcomes are exploratory; they do not validate hardware."""

import importlib.util
import shutil
from copy import deepcopy
from pathlib import Path

import pytest
from garage_example_cases import (
    assert_case_checks,
    cases,
    fixture,
    solve_design,
    solved,
)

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
def design():
    return fixture("loader")


def run(design, bench, corner="nominal"):
    solution = solve_design(design, bench, corner)
    assert solution.wave["engine"] == "ngspice"
    return {**solution.wave, "checks": solution.checks()}


def test_discharge_targets_do_not_relabel_the_esp32_operating_range(design):
    spec = design["simulation_spec"]
    assumptions = set(spec["assumed_requirements"])
    for bench in spec["testbenches"]:
        for check in bench["assertions"]:
            if check["id"] in {"buck-after", "rail-off"}:
                assert check["requirement"] in assumptions
            if check["id"] in {"buck-before", "rail-before-cutoff"}:
                assert check["requirement"] not in assumptions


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


def test_regulated_output_follows_the_varied_precision_divider(design):
    """The derated corner moves both divider resistors by 0.1 % in the direction that lowers the output."""
    bench = next(item for item in design["simulation_spec"]["testbenches"] if item["id"] == "input-inrush")
    ratio, settled = {}, {}
    for corner in bench["corners"]:
        parts = {part.ref: part for part in resolve_elements(design, corner)}
        if corner["id"] == "derated":
            assert parts["R10"].parameters["value"] == pytest.approx(99900)
            assert parts["R11"].parameters["value"] == pytest.approx(42242.2)
        ratio[corner["id"]] = 1 + parts["R10"].parameters["value"] / parts["R11"].parameters["value"]
        traces = solved("loader", "input-inrush", corner["id"]).wave["traces"]
        settled[corner["id"]] = next(trace["values"][-1] for trace in traces if trace["name"] == "buck")
    assert ratio["derated"] == pytest.approx(1 + 99900 / 42242.2)
    assert settled["derated"] / settled["nominal"] == pytest.approx(ratio["derated"] / ratio["nominal"], rel=2e-4)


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


@pytest.mark.parametrize(("bench", "corner"), cases("loader"))
def test_every_case_fails_exactly_the_checks_that_the_readme_explains(design, bench, corner):
    assert_case_checks("loader", bench, corner)
    if bench == "relay-stuck" and corner in ("nominal", "led-open", "contact-open"):
        circuit = deepcopy(design)
        testbench = next(item for item in circuit["simulation_spec"]["testbenches"] if item["id"] == bench)
        testbench["probes"].append({"id": "gpio-door", "kind": "voltage", "net": "GPIO25"})
        traces = run(circuit, bench, corner)["traces"]
        gpio = next(trace["values"] for trace in traces if trace["name"] == "gpio-door")
        assert max(gpio) > 2.0
    if bench.startswith("auto-reset"):
        # Bench limits are inclusive. Neither logic signal may finish exactly at its threshold.
        traces = solved("loader", bench, corner).wave["traces"]
        final = {trace["name"]: trace["values"][-1] for trace in traces}
        assert final["en"] < 0.6 if bench == "auto-reset-reset-request" else final["en"] > 2.475
        assert final["boot"] < 0.6 if bench == "auto-reset-boot-select" else final["boot"] > 2.475


@pytest.mark.parametrize("corner", ["nominal", "weak-drive", "strong-drive"])
def test_the_long_steps_of_the_holding_command_change_no_verdict(design, corner):
    """The current models hold the relay in 200 us steps. Half of that gives the same answers."""
    halved = deepcopy(design)
    bench = next(item for item in halved["simulation_spec"]["testbenches"] if item["id"] == "lock-command")
    assert bench["step_s"] == 2e-4
    bench["step_s"] = 1e-4
    long, short = ({check["name"]: check for check in checks} for checks in (
        solved("loader", "lock-command", corner).checks(), run(halved, "lock-command", corner)["checks"]))
    assert {name: check["status"] for name, check in long.items()} == {name: check["status"] for name, check in short.items()}
    assert long["command-duration"]["value"] == pytest.approx(short["command-duration"]["value"], abs=5e-6)


def with_switch_inductors(design: dict, count: int) -> dict:
    circuit = deepcopy(design)
    bindings = circuit["simulation_spec"]["bindings"]
    inductor = next(part for part in circuit["components"] if part["ref"] == "L1")
    if count == 0:
        circuit["components"].remove(inductor)
        del bindings["L1"]
    elif count == 2:
        circuit["components"].append({**inductor, "ref": "L2"})
        bindings["L2"] = bindings["L1"]
    return circuit


def compile_inrush(circuit: dict) -> dict:
    bench = next(item for item in circuit["simulation_spec"]["testbenches"] if item["id"] == "input-inrush")
    return compile_circuit(circuit, bench, {})


@pytest.mark.parametrize("inductor_count", [0, 2])
def test_buck_refuses_an_ambiguous_switch_inductor(design, inductor_count):
    with pytest.raises(ValueError, match="INDUCTOR: U2"):
        compile_inrush(with_switch_inductors(design, inductor_count))


@pytest.mark.parametrize("inductor_count", [0, 1, 2])
def test_earlier_buck_uses_only_an_unambiguous_switch_inductor(loader, inductor_count):
    compiled = compile_inrush(with_switch_inductors(loader.load_design({"lmr36510a": "2"}), inductor_count))
    # The generated switch-voltage law must read the resolved post-inductor node.
    control = next(line for line in compiled["deck"].splitlines() if line.startswith("bbuckswi"))
    output = f"v({compiled['nodes']['BUCK_3V3']},0)"
    fallback = f"v({compiled['nodes']['BUCK_FB']},0)"
    assert (output in control) == (inductor_count == 1)
    assert (fallback in control) == (inductor_count != 1)
