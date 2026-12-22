"""Exploratory stress simulations are not hardware qualification."""

import importlib
import shutil
from pathlib import Path

import pytest

from tracecad.sim import service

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
            assert points[1:3] == [[0.25, voltage], [0.85, 0.0]]


@pytest.mark.parametrize("bench", ["decay-12v", "decay-30v", "usb-transitions"])
@pytest.mark.parametrize("load", ["heavy", "light"])
def test_stress_runs_report_known_check_results(design, bench, load):
    result = service.run(design, {"bench": f"{bench}-{load}", "corner": "low-threshold"})
    assert result["status"] == "simulated", result
    checks = {check["name"]: check for check in result["checks"]}
    assert checks
    assert all(check["status"] in {"pass", "fail"} for check in checks.values()), checks
    if bench == "usb-transitions":
        assert checks["handover-minimum"]["status"] == "fail"
        assert checks["fuse-peak"]["status"] == "fail"
    else:
        assert checks["below-minimum-enabled"]["status"] == ("fail" if load == "heavy" else "pass")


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
