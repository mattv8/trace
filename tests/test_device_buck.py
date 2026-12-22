import math
import subprocess

import pytest

from tracecad.sim.connectivity import Element
from tracecad.sim.devices import buck


def simulate(tmp_path, source, load="33", duration="0.06", enable=None):
    part = Element("U1", "lmr36510a", ("0", "vin", "enable", "0", "fb", "vcc", "boot", "sw", "0"), {}, {})
    deck = [
        "Buck transient",
        *buck.emit(part, 0, None),
        f"Vin vin 0 {source}",
        f"Ven enable 0 {enable}" if enable else "Ren vin enable 1",
        "Lout sw lx 22u",
        "Rind lx out 0.165",
        "Cout out 0 47u",
        "Rtop out fb 100k",
        "Rbottom fb 0 43.2k",
        f"Rload out 0 {load}",
        ".control",
        f"tran 10u {duration}",
        "wrdata result.txt v(out) i(vinputz0) i(vsensez0)",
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


def test_buck_rejects_invalid_feedback_ratio():
    for value in (0, -1, math.inf, math.nan, 1000):
        with pytest.raises(ValueError):
            buck.validate({"feedback_ratio": value})


def test_buck_startup_dropout_and_shutdown(tmp_path):
    samples = simulate(tmp_path, "PWL(0 0 1u 12 0.02 12 0.02001 3.38 0.04 3.38 0.04001 0 0.06 0)")
    assert at(samples, 0.001) < 2
    assert 3.1 < at(samples, 0.018) < 3.5
    assert 2.8 < at(samples, 0.038) < 3.3
    assert at(samples, 0.058) < 0.2
    assert at(samples, 0.018, 3) > 0


def test_buck_current_limit(tmp_path):
    samples = simulate(tmp_path, "PWL(0 0 1u 12 0.03 12)", load="0.5", duration="0.03")
    assert at(samples, 0.025) < 1.5
    assert 1 < at(samples, 0.025, 5) < 2.2


def test_buck_enable_shutdown(tmp_path):
    samples = simulate(tmp_path, "12", enable="PWL(0 0 0.005 0 0.00501 5 0.03 5 0.03001 0 0.06 0)")
    assert at(samples, 0.004) < 0.1
    assert 3.1 < at(samples, 0.025) < 3.5
    assert at(samples, 0.058) < 0.2
