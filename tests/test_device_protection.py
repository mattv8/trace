import shutil
import subprocess

import pytest

from tracecad.sim.connectivity import Element
from tracecad.sim.devices.protection import FUSE0466, SMAJ33A, SS110


@pytest.mark.parametrize("device", [FUSE0466, SMAJ33A, SS110])
def test_protection_contract(device):
    device.validate(device.DEFAULTS)
    with pytest.raises(ValueError):
        device.validate({**device.DEFAULTS, next(iter(device.DEFAULTS)): float("nan")})
    part = Element("D", "test", ("a", "0"), device.DEFAULTS, {})
    assert device.emit(part, 4, None)


@pytest.mark.parametrize(("device", "voltage", "expected"), [
    (SS110, 0.5, (0.01, 2.0)),
    (SS110, -24.0, (-0.001, 0.0)),
    (SMAJ33A, -53.3, (-8.0, -7.0)),
    (FUSE0466, 0.106, (0.99, 1.01)),
])
def test_real_ngspice_operating_point(tmp_path, device, voltage, expected):
    if not shutil.which("ngspice"):
        pytest.skip("ngspice unavailable")
    part = Element("D", "test", ("a", "0"), device.DEFAULTS, {})
    observable = device.CURRENTS[0]
    output = tmp_path / "result.txt"
    deck = "\n".join([
        "device test", *device.emit(part, 0, None), f"vsource a 0 {voltage}",
        ".control", "op", f"wrdata {output} i(v{observable}z0)", "quit", ".endc", ".end",
    ])
    path = tmp_path / "test.cir"
    path.write_text(deck)
    result = subprocess.run(["ngspice", "-b", str(path)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    current = float(output.read_text().split()[-1])
    assert expected[0] < current < expected[1]


@pytest.mark.parametrize(("fault", "current_bounds"), [
    ("open", (-1e-9, 1e-9)), ("short", (999999, 1000001)),
])
def test_fuse_faults_with_solver(tmp_path, fault, current_bounds):
    if not shutil.which("ngspice"):
        pytest.skip("ngspice unavailable")
    part = Element("F", "fuse0466", ("a", "0"), FUSE0466.DEFAULTS, {})
    output = tmp_path / "result.txt"
    deck = "\n".join([
        "fuse test", *FUSE0466.emit(part, 0, fault), "vsource a 0 1",
        ".control", "op", f"wrdata {output} i(vfusez0)", "quit", ".endc", ".end",
    ])
    path = tmp_path / "test.cir"
    path.write_text(deck)
    result = subprocess.run(["ngspice", "-b", str(path)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    current = float(output.read_text().split()[-1])
    assert current_bounds[0] <= current <= current_bounds[1]
