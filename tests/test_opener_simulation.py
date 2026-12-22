"""Simulation outcomes are exploratory; they do not validate hardware."""

import importlib.util
import math
import shutil
from pathlib import Path

import pytest

from tracecad.sim import service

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
    if bench == "slow-decay" and corner == "derated":
        assert checks["below-minimum-enabled"]["status"] == "fail"
    if bench in {"slow-decay", "brownout"}:
        for check_id in ("rail-before-cutoff", "rail-off", "reset-asserted"):
            assert checks[check_id]["status"] == "pass", checks[check_id]
    if bench == "usb-handover":
        assert checks["handover-minimum"]["status"] == "fail"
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
