import shutil
import subprocess

import pytest

from tracecad.sim.connectivity import Element
from tracecad.sim.devices import photomos


def test_photomos_contract_and_validation():
    assert photomos.TERMINALS == ("anode", "cathode", "a", "b")
    photomos.validate(photomos.DEFAULTS)
    with pytest.raises(ValueError):
        photomos.validate({**photomos.DEFAULTS, "on_resistance": -1})
    part = Element("K", "aqy212sx", ("in", "0", "out", "0"), photomos.DEFAULTS, {})
    assert any("vledz3" in line for line in photomos.emit(part, 3, None))


@pytest.mark.parametrize(("fault", "closed"), [
    (None, True), ("led_open", False), ("contact_open", False), ("contact_short", True),
])
def test_real_ngspice_contact_and_faults(tmp_path, fault, closed):
    if not shutil.which("ngspice"):
        pytest.skip("ngspice unavailable")
    part = Element("K", "aqy212sx", ("drive", "0", "out", "0"), photomos.DEFAULTS, {})
    output = tmp_path / "result.txt"
    deck = "\n".join([
        "photomos test", *photomos.emit(part, 0, fault),
        "vdrive source 0 3.3", "rdrive source drive 430", "vload out 0 1",
        ".control", "op", f"wrdata {output} i(vcontactz0)", "quit", ".endc", ".end",
    ])
    path = tmp_path / "test.cir"
    path.write_text(deck)
    result = subprocess.run(["ngspice", "-b", str(path)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    current = float(output.read_text().split()[-1])
    assert (current > 0.1) is closed


def test_real_ngspice_switch_delays_and_hysteresis(tmp_path):
    if not shutil.which("ngspice"):
        pytest.skip("ngspice unavailable")
    part = Element("K", "aqy212sx", ("drive", "0", "out", "0"), photomos.DEFAULTS, {})
    output = tmp_path / "transient.txt"
    deck = "\n".join([
        "photomos transient", *photomos.emit(part, 0, None),
        "idrive 0 drive pwl(0 0 1m 0 1.001m 1.2m 3m 1.2m 3.001m 0.875m 5m 0.875m 5.001m 0.7m)",
        "vload out 0 1", ".control", "tran 5u 6m",
        f"wrdata {output} i(vcontactz0)", "quit", ".endc", ".end",
    ])
    path = tmp_path / "transient.cir"
    path.write_text(deck)
    result = subprocess.run(["ngspice", "-b", str(path)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    samples = [tuple(map(float, line.split())) for line in output.read_text().splitlines()]
    def at(time):
        return min(samples, key=lambda sample: abs(sample[0] - time))[1]
    assert at(0.0014) < 0.01
    assert at(0.0018) > 0.1
    assert at(0.0045) > 0.1
    assert at(0.00504) > 0.1
    assert at(0.0052) < 0.01
