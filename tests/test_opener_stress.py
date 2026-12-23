"""Exploratory stress simulations are not hardware qualification."""

import importlib
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from tracecad.garage_characterization import Point, Series
from tracecad.sim import service
from tracecad.sim.connectivity import resolve_elements

SIMULATION_DIR = Path(__file__).resolve().parents[1] / "examples/garage-controller/simulation"
pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")


@pytest.fixture(scope="module")
def design():
    import sys

    sys.path.insert(0, str(SIMULATION_DIR))
    try:
        return importlib.import_module("stress").load_design()
    finally:
        sys.path.remove(str(SIMULATION_DIR))


def test_decay_uses_low_device_thresholds_and_distinct_loads(design):
    benches = {bench["id"]: bench for bench in design["simulation_spec"]["testbenches"]}
    for voltage in (12, 30):
        for name, resistance in (("heavy", 6.6), ("light", 33.0)):
            bench = benches[f"decay-{voltage}v-{name}"]
            assert next(load for load in bench["loads"] if load["net"] == "3V3")["resistance_ohm"] == resistance
            assert bench["corners"][0]["parameters"]["U6"]["threshold"] == 2.871
            assert bench["corners"][0]["parameters"]["U2"]["uvlo_falling"] == 3.1
            points = next(source for source in bench["sources"] if source["id"] == "accessory")["points"]
            assert points == [[0.0, 0.0], [0.011, voltage], [0.25, voltage], [0.85, 0.0], [1.0, 0.0]]


@pytest.mark.parametrize(("load", "expected_uf"), [
    ("light", [88, 53, 88, 88]), ("heavy", [70.4, 42.4, 70.4, 70.4]),
])
def test_usb_transition_resolves_effective_storage_capacitance(design, load, expected_uf):
    bench = next(item for item in design["simulation_spec"]["testbenches"] if item["id"] == f"usb-transitions-{load}")
    parts = {part.ref: part for part in resolve_elements(design, bench["corners"][0])}
    assert [parts[ref].parameters["value"] * 1e6 for ref in ("C16", "C17", "C25", "C28")] == pytest.approx(expected_uf)


@pytest.mark.parametrize("bench", ["decay-12v", "decay-30v", "usb-transitions"])
@pytest.mark.parametrize("load", ["heavy", "light"])
def test_stress_runs_report_known_check_results(design, bench, load):
    result = service.run(design, {"bench": f"{bench}-{load}", "corner": "low-threshold"})
    assert result["status"] == "simulated", result
    checks = {check["name"]: check for check in result["checks"]}
    assert checks
    assert all(check["status"] in {"pass", "fail"} for check in checks.values()), checks
    if bench == "usb-transitions":
        assert checks["handover-minimum"]["status"] == "pass", checks["handover-minimum"]
        assert checks["fuse-peak"]["status"] == "fail"
    else:
        assert checks["rail-before-cutoff"]["status"] == "pass", checks["rail-before-cutoff"]
        assert checks["below-minimum-enabled"]["status"] == "pass", checks["below-minimum-enabled"]


@pytest.mark.parametrize(
    ("bench", "expected"),
    [
        ("usb-only", {"cc1", "cc2", "vbus-sense", "mux-primary-reverse"}),
        ("tvs-disturbance", {"tvs-current", "protected-clamp", "fuse-peak"}),
        ("door-stress", {"led-on", "contact-on", "contact-release"}),
        ("door-weak", {"led-on", "contact-on", "contact-release"}),
        ("door-strong", {"led-on", "contact-on", "contact-release"}),
    ],
)
def test_supplemental_benches_run_with_explicit_checks(design, bench, expected):
    result = service.run(design, {"bench": bench, "corner": "nominal"})
    assert result["status"] == "simulated", result
    checks = {check["name"]: check for check in result["checks"]}
    assert expected <= checks.keys()
    assert all(checks[key]["status"] == "pass" for key in expected), checks
    assert all(check["status"] in {"pass", "fail"} for check in checks.values()), checks


def test_characterization_variants_are_independent_and_bounded(design):
    stress = importlib.import_module("stress")
    varied = stress.sensitivity_design(stress.example_inputs())
    benches = varied["simulation_spec"]["testbenches"]
    original = design["simulation_spec"]["testbenches"]
    assert len(benches) == len(original)
    assert sum(len(b["corners"]) or 1 for b in benches) <= 32
    assert [b for b in benches if b["id"] != "door-stress"] == [
        b for b in original if b["id"] != "door-stress"
    ]
    corners = next(b for b in benches if b["id"] == "door-stress")["corners"]
    by_id = {c["id"]: c for c in corners}
    assert {"sensitivity-nominal", "C24-low", "C24-high", "U1-gpio_r-low", "U1-gpio_r-high"} <= by_id.keys()
    assert by_id["C24-low"]["variations"]["C24"]["derating"] == pytest.approx(0.5)
    assert by_id["C24-high"]["source_resistance_ohm"]["gpio-door"] == 25
    assert by_id["U1-gpio_r-low"]["variations"]["C24"]["derating"] == pytest.approx(0.7)
    assert by_id["U1-gpio_r-high"]["source_resistance_ohm"]["gpio-door"] == 33


def test_characterization_rejects_unimplemented_bindings(design):
    stress = importlib.import_module("stress")
    unsupported = Series("mux_hysteresis", "U3", "TPS2116", "V", "estimate", "test",
                         "supply_v", {"temperature_c": 25.0}, (Point(3.3, 0.01, 0.0),),
                         quantity="pr1_hysteresis")
    with pytest.raises(ValueError, match="unsupported"):
        stress.sensitivity_design([(unsupported, {"supply_v": 3.3, "temperature_c": 25.0})])


@pytest.mark.parametrize(("index", "field", "value"), [
    (0, "bias_v", 12.0), (0, "temperature_c", 50.0),
    (1, "supply_v", 12.0), (1, "temperature_c", 50.0),
])
def test_rejects_unrelated_stress_characterization(design, index, field, value):
    stress = importlib.import_module("stress")
    series, conditions = stress.example_inputs()[index]
    if field == series.axis:
        series = replace(series, points=(Point(value, series.points[0].value, series.points[0].uncertainty),))
    else:
        series = replace(series, fixed={**series.fixed, field: value})
    with pytest.raises(ValueError, match="condition"):
        stress.sensitivity_design([(series, {**conditions, field: value})])


def test_characterization_changes_simulated_relay_current(design):
    stress = importlib.import_module("stress")
    varied = stress.sensitivity_design(stress.example_inputs())
    low = service.run(varied, {"bench": "door-stress", "corner": "U1-gpio_r-low"})
    high = service.run(varied, {"bench": "door-stress", "corner": "U1-gpio_r-high"})
    assert low["status"] == high["status"] == "simulated"
    low_check = next(c for c in low["checks"] if c["name"] == "led-on")
    high_check = next(c for c in high["checks"] if c["name"] == "led-on")
    assert low_check["value"] != high_check["value"]


def test_efficiency_and_multiple_capacitors_vary_one_at_a_time(design):
    stress = importlib.import_module("stress")
    inputs = stress.example_inputs()
    inputs.extend([
        (Series("efficiency", "U2", "LMR36510ADDAR", "ratio", "estimate", "illustrative test",
                "input_v", {"output_v": 3.3, "load_a": 0.1, "temperature_c": 25.0},
                (Point(20.0, 0.8, 0.1),)),
         {"input_v": 20.0, "output_v": 3.3, "load_a": 0.1, "temperature_c": 25.0}),
        (Series("capacitance_ratio", "C25", "GRM31CR60J227ME11L", "ratio", "estimate",
                "illustrative test", "bias_v", {"temperature_c": 25.0},
                (Point(3.3, 0.6, 0.1),)),
         {"bias_v": 3.3, "temperature_c": 25.0}),
    ])
    varied = stress.sensitivity_design(inputs)
    bench = next(b for b in varied["simulation_spec"]["testbenches"] if b["id"] == "door-stress")
    corners = {c["id"]: c for c in bench["corners"]}
    assert corners["U2-efficiency-low"]["parameters"]["U2"]["efficiency"] == pytest.approx(0.7)
    assert corners["C25-high"]["parameters"]["U2"]["efficiency"] == pytest.approx(0.8)
    assert corners["C25-high"]["variations"]["C24"]["derating"] == pytest.approx(0.7)
    assert corners["C24-low"]["variations"]["C25"]["derating"] == pytest.approx(0.6)
    result = service.run(varied, {"bench": "door-stress", "corner": "U2-efficiency-low"})
    assert result["status"] == "simulated", result


@pytest.mark.parametrize(("input_v", "output_v", "load_a"), [
    (0.0, 3.3, 0.1), (12.0, 3.3, 0.1), (20.0, 5.0, 0.1), (20.0, 3.3, 0.2),
])
def test_stress_efficiency_rejects_unrelated_points(design, input_v, output_v, load_a):
    stress = importlib.import_module("stress")
    fixed = {"output_v": output_v, "load_a": load_a, "temperature_c": 25.0}
    series = Series("efficiency", "U2", "LMR36510ADDAR", "ratio", "estimate", "test",
                    "input_v", fixed, (Point(input_v, 0.8, 0.1),))
    with pytest.raises(ValueError, match="condition"):
        stress.sensitivity_design([(series, {**fixed, "input_v": input_v})])
