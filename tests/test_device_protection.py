import hashlib
import math
import shutil
import subprocess

import pytest

from tracecad.sim.connectivity import Element
from tracecad.sim.devices import DEVICES, describe
from tracecad.sim.devices.fuse import FUSE0466, ThermalFuse
from tracecad.sim.devices.protection import SMAJ33A, SS110, TVS
from tracecad.sim.models import inspect, resolve

# Released manifests, and the lines each one still emits for nodes "a" and "0" at index 4.
RELEASED = {
    "fuse0466": ("b1dba01ac8b25d402faa2190219af834dae6bb162e2b5392f0381eb6a468489b",
                 ["vfusez4 a fusez4 0", "rfusez4 fusez4 0 0.106"]),
    "smaj33a": ("8a0bd1769ad660a9f8527e2db7d99febde39f466d5dabcc4fa61474e90b7a382", [
        "vjunctionz4 a junctionz4 0", ".model tvsforwardz4 d(is=1e-12 n=1.5)", "dforwardz4 junctionz4 0 tvsforwardz4",
        "bclampz4 junctionz4 0 i=-max(0,(-v(junctionz4,0)-38.649999999999999)/1.95)"]),
    "ss110": ("e2ca4ecda993051787b79534ce4fcbf9079b43999e052119d326c6820e2fd087", [
        "vjunctionz4 a junctionz4 0",
        ".model diodez4 d(is=1.7007000000000002e-05 n=2.0865 rs=0.088791999999999996 bv=100 ibv=0.001)",
        "ddiodez4 junctionz4 0 diodez4"]),
}


def _part(name: str, version: str | None = None) -> Element:
    manifest = describe(name, version)
    return Element("D", name, ("a", "0"), dict(manifest["parameters"]), manifest)


def _current(tmp_path, lines: list[str], observable: str, volts: float) -> float:
    if not shutil.which("ngspice"):
        pytest.skip("ngspice unavailable")
    output, path = tmp_path / "result.txt", tmp_path / "test.cir"
    path.write_text("\n".join(["device test", *lines, f"vsource a 0 {volts}", ".control", "op",
                               f"wrdata {output} i(v{observable}z0)", "quit", ".endc", ".end"]))
    result = subprocess.run(["ngspice", "-b", str(path)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    return float(output.read_text().split()[-1])


@pytest.mark.parametrize("device", [FUSE0466, ThermalFuse, SMAJ33A, TVS, SS110])
def test_protection_contract(device):
    device.validate(device.DEFAULTS)
    for name in device.DEFAULTS:
        for invalid in (float("nan"), -1.0, True):
            with pytest.raises(ValueError):
                device.validate({**device.DEFAULTS, name: invalid})
    part = Element("D", "test", ("a", "0"), device.DEFAULTS, {})
    assert device.emit(part, 4, None)
    with pytest.raises(ValueError):
        device.emit(part, 4, "contact_open")


@pytest.mark.parametrize("name", RELEASED)
def test_released_version_keeps_its_manifest_and_circuit(name):
    digest, lines = RELEASED[name]
    current = inspect(name)
    component = {"mpn": current["mpn"], "footprint": current["footprint"],
                 "pins": {pad: f"net{pad}" for pad in current["pin_map"].values()}}
    saved = resolve(component, {"model": name, "pin_map": current["pin_map"], "digest": digest})
    assert (saved["digest"], saved["version"]) == (digest, "1")
    assert "states" not in saved
    part = Element("D", name, ("a", "0"), dict(saved["parameters"]), saved)
    assert DEVICES[name].emit(part, 4, None) == lines


@pytest.mark.parametrize("name", ["fuse0466", "smaj33a"])
def test_current_version_documents_its_states_and_sources(name):
    manifest = inspect(name)
    assert manifest["version"] == "2"
    assert manifest["states"]
    assert manifest["characterization"]["facts"]
    assert all(fact["source"] for fact in manifest["characterization"]["facts"].values())
    assert set(manifest["characterization"]["assumptions"]) & set(manifest["parameters"])


@pytest.mark.parametrize(("name", "volts", "expected"), [
    ("ss110", 0.5, (0.01, 2.0)),
    ("ss110", -24.0, (-0.001, 0.0)),
    ("smaj33a", -53.3, (-8.0, -7.0)),
    ("fuse0466", 0.106, (0.99, 1.01)),
])
def test_released_operating_point(tmp_path, name, volts, expected):
    part = _part(name, "1")
    assert expected[0] < _current(tmp_path, DEVICES[name].emit(part, 0, None), part.manifest["currents"][0], volts) < expected[1]


@pytest.mark.parametrize("version", ["1", "2"])
@pytest.mark.parametrize(("fault", "current_bounds"), [
    ("open", (-1e-9, 1e-9)), ("short", (999999, 1000001)),
])
def test_fuse_faults_with_solver(tmp_path, version, fault, current_bounds):
    lines = FUSE0466.emit(_part("fuse0466", version), 0, fault)
    assert current_bounds[0] <= _current(tmp_path, lines, "fuse", 1.0) <= current_bounds[1]


def test_operating_point_shows_the_heated_element_and_its_overload(tmp_path):
    """Opening needs time, so a settled overload keeps conducting and reports a melting fraction above 1."""
    lines = FUSE0466.emit(_part("fuse0466"), 0, None)
    assert _current(tmp_path, lines, "fuse", 0.75 * 0.1315) == pytest.approx(0.75, rel=1e-2)
    assert _current(tmp_path, lines, "fuse", 1.0) == pytest.approx(1 / (0.106 * 1.9), rel=1e-3)


@pytest.mark.parametrize("name", ["fuse0466", "smaj33a"])
def test_operating_point_needs_no_fallback_at_any_ambient(name):
    """In a large circuit the solver's fallbacks may fail, so a device must not depend on them."""
    if not shutil.which("ngspice"):
        pytest.skip("ngspice unavailable")
    for ambient in range(-55, 126, 5):
        for volts in (0.0, 24.0):
            lines = DEVICES[name].emit(_part(name), 0, None, ambient_c=float(ambient))
            deck = "\n".join(["start", *lines, f"vsource a 0 {volts * 1e-3}", ".op", ".end"])
            result = subprocess.run(["ngspice", "-b"], input=deck, capture_output=True, text=True, check=True)
            assert "stepping" not in result.stdout + result.stderr, (ambient, volts)


def _operating_point(tmp_path, lines: list[str], stimulus: list[str], vectors: list[str]) -> list[float]:
    if not shutil.which("ngspice"):
        pytest.skip("ngspice unavailable")
    output, path = tmp_path / "result.txt", tmp_path / "test.cir"
    path.write_text("\n".join(["device test", *lines, *stimulus, ".control", "op",
                               f"wrdata {output} {' '.join(vectors)}", "quit", ".endc", ".end"]))
    result = subprocess.run(["ngspice", "-b", str(path)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    return [float(value) for value in output.read_text().split()[1::2]]


@pytest.mark.parametrize("guess", [0.0, -5.0, -20.0])
@pytest.mark.parametrize("volts", [-1.3, -0.65, -0.3, 3.4, 20.0])
def test_a_suppressor_never_cools_itself_into_a_generator(tmp_path, volts, guess):
    """A heat state below ambient would lower the breakdown voltage until the clamp feeds its own cooling.

    The solver may pass such a state during its search, here from the guess. It must not settle there.
    """
    part = _part("smaj33a")
    lines = SMAJ33A.emit(Element("D1", "smaj33a", ("0", "a"), part.parameters, part.manifest), 0, None)
    stress, into_anode = _operating_point(
        tmp_path, lines, [f"vsource a 0 {volts}", f".nodeset v(stressz0)={guess}"], ["v(stressz0)", "i(vjunctionz0)"])
    assert stress >= -1e-9
    assert -volts * into_anode >= -1e-9
    forward = 1e-12 * (math.exp(-volts / (1.5 * 0.025865)) - 1) if volts < 0 else 0.0
    assert into_anode == pytest.approx(forward, rel=0.05, abs=1e-6)


@pytest.mark.parametrize(("change", "message"), [
    ({"body_share": 0.8, "board_share": 0.5}, "share"),
    ({"melting_i2t": 1e3}, "time"),
    ({"hot_ratio": 0.9}, "hot_ratio"),
])
def test_contradictory_fuse_data_are_refused(change, message):
    with pytest.raises(ValueError, match=message):
        ThermalFuse.validate({**ThermalFuse.DEFAULTS, **change})


@pytest.mark.parametrize("ambient", [-270.0, 260.0])
def test_fuse_refuses_an_ambient_outside_its_model(ambient):
    with pytest.raises(ValueError, match="ambient"):
        FUSE0466.emit(_part("fuse0466"), 0, None, ambient_c=ambient)


def test_generic_models_accept_any_package():
    for name in ("thermal_fuse", "tvs"):
        manifest = inspect(name)
        assert (manifest["mpn"], manifest["pin_map"]) == ("", {})
        component = {"mpn": "ANY", "footprint": "Any:Package", "pins": {"A": "IN", "C": "OUT"}}
        resolved = resolve(component, {"model": name, "pin_map": dict(zip(manifest["terminals"], "AC", strict=True))})
        assert resolved["digest"] == manifest["digest"]


def test_emitted_lines_are_deterministic():
    lines = "\n".join(FUSE0466.emit(_part("fuse0466"), 3, None) + SMAJ33A.emit(_part("smaj33a"), 5, None))
    again = "\n".join(FUSE0466.emit(_part("fuse0466"), 3, None) + SMAJ33A.emit(_part("smaj33a"), 5, None))
    assert hashlib.sha256(lines.encode()).digest() == hashlib.sha256(again.encode()).digest()
