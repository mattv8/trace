import math
import subprocess

import pytest

from tracecad.sim.connectivity import Element
from tracecad.sim.devices import buck

PINS = ("0", "vin", "enable", "0", "fb", "vcc", "boot", "sw", "0")
INDUCTOR = Element("L1", "inductor", ("sw", "lx"), {"value": 22e-6}, {})
VERSIONS = pytest.mark.parametrize("version", ["1", "2", "3", "4"])


def simulate(tmp_path, version, source, load="33", duration="0.06", enable=None):
    part = Element("U1", "lmr36510a", PINS, {}, {"version": version})
    context = buck.context(part, [part, INDUCTOR], {})
    deck = [
        "Buck transient",
        *buck.emit(part, 0, None, **context),
        f"Vin vin 0 {source}",
        f"Ven enable 0 {enable}" if enable else "Ren vin enable 1",
        "Lout sw lx 22u",
        "Vsense lx ly 0",
        "Rind ly out 0.165",
        "Cout out 0 47u",
        "Rtop out fb 100k",
        "Rbottom fb 0 43.2k",
        f"Rload out 0 {load}",
        ".control",
        f"tran 10u {duration}",
        "wrdata result.txt v(out) i(vinputz0) i(vsense)",
        "quit",
        ".endc",
        ".end",
    ]
    (tmp_path / "test.cir").write_text("\n".join(deck))
    result = subprocess.run(["ngspice", "-b", "test.cir"], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    return [tuple(map(float, row.split())) for row in (tmp_path / "result.txt").read_text().splitlines()]


def at(samples, time, column=1):
    return min(samples, key=lambda row: abs(row[0] - time))[column]


def test_released_versions_reject_invalid_feedback_ratio():
    for value in (0, -1, math.inf, math.nan, 1000):
        with pytest.raises(ValueError):
            buck.validate({"feedback_ratio": value})


def test_parameters_belong_to_one_version():
    buck.validate({"efficiency": 0.8})
    buck.validate({"light_load_rise": 0.005})
    with pytest.raises(ValueError):
        buck.validate({"efficiency": 0.8, "light_load_rise": 0.005})


@VERSIONS
def test_startup_dropout_and_shutdown(tmp_path, version):
    samples = simulate(tmp_path, version, "PWL(0 0 1u 12 0.02 12 0.02001 3.38 0.04 3.38 0.04001 0 0.06 0)")
    assert at(samples, 0.001) < 2
    assert 3.1 < at(samples, 0.018) < 3.5
    assert 2.8 < at(samples, 0.038) < 3.3
    assert at(samples, 0.058) < 0.2
    assert at(samples, 0.018, 3) > 0


@pytest.mark.parametrize("version", ["1", "2"])
def test_assumed_loop_limits_the_current(tmp_path, version):
    samples = simulate(tmp_path, version, "PWL(0 0 1u 12 0.03 12)", load="0.5", duration="0.03")
    assert at(samples, 0.025) < 1.5
    assert 1 < at(samples, 0.025, 5) < 2.2


@pytest.mark.parametrize("version", ["3", "4"])
def test_current_limit_ends_in_periodic_restarts(tmp_path, version):
    samples = simulate(tmp_path, version, "PWL(0 0 1u 12 0.03 12)", load="0.1", duration="0.15")
    limits = buck.DEFAULTS
    limited = [row[5] for row in samples if 0.006 < row[0] < 0.018]
    assert limits["valley_limit"] < min(limited) <= max(limited) < limits["peak_limit"]
    # Feedback is below the 0.4 V trip, so the converter pauses 20 ms after the start and restarts 94 ms later.
    assert max(row[5] for row in samples if 0.023 < row[0] < 0.110) < 0.01
    assert at(samples, 0.125, 5) > limits["valley_limit"]


@VERSIONS
def test_enable_shutdown(tmp_path, version):
    samples = simulate(tmp_path, version, "12", enable="PWL(0 0 0.005 0 0.00501 5 0.03 5 0.03001 0 0.06 0)")
    assert at(samples, 0.004) < 0.1
    assert 3.1 < at(samples, 0.025) < 3.5
    assert at(samples, 0.058) < 0.2


@pytest.mark.parametrize("version", ["3", "4"])
def test_current_version_stops_switching_within_microseconds(tmp_path, version):
    samples = simulate(tmp_path, version, "12", load="6.6", duration="0.011",
                       enable="PWL(0 0 0.001 0 0.00101 5 0.01 5 0.01001 0)")
    crossing = 0.01 + 1e-5 * (1 - buck.DEFAULTS["enable_falling"] / 5)
    assert at(samples, 0.0099, 5) == pytest.approx(0.5, rel=0.03)
    assert abs(at(samples, crossing + 2e-5, 5)) < 0.05


@pytest.mark.parametrize("version", ["3", "4"])
def test_current_version_needs_one_inductor(version):
    part = Element("U1", "lmr36510a", PINS, {}, {"version": version})
    second = Element("L2", "inductor", ("sw", "0"), {"value": 1e-6}, {})
    for parts, corner in (([part], {}), ([part, INDUCTOR, second], {}), ([part, INDUCTOR], {"faults": {"L1": "open"}})):
        with pytest.raises(ValueError, match="INDUCTOR: U1"):
            buck.emit(part, 0, None, **buck.context(part, parts, corner))
