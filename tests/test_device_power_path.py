"""Independent ngspice checks for the exploratory power-path models."""

import math
import re
import subprocess

import pytest

from tracecad.sim.connectivity import Element
from tracecad.sim.devices.power_path import AP2112, TPS2116


def solve(device, nodes, sources, load, vectors):
    part = Element("U1", "device", tuple(nodes), dict(device.DEFAULTS), {})
    deck = "\n".join(
        ["power path test", *device.emit(part, 0, None), *sources, load,
         ".control", "op", f"print {' '.join(vectors)}", "quit", ".endc", ".end"]
    )
    result = subprocess.run(
        ["ngspice", "-b"], input=deck, text=True, capture_output=True, check=True
    )
    assert "singular matrix" not in result.stderr.lower(), result.stderr
    values = {}
    for name, value in re.findall(r"(?im)^\s*(\S+)\s*=\s*([-+0-9.e]+)", result.stdout):
        values[name.lower()] = float(value)
    return [values[vector.lower()] for vector in vectors]


@pytest.mark.parametrize(
    ("primary", "secondary", "priority", "expected"),
    [(5, 4, 2, 5), (5, 4, 0, 4), (0, 4, 0, 4)],
)
def test_mux_priority_handover(primary, secondary, priority, expected):
    out, first, second = solve(
        TPS2116, ("0", "out", "in1", "pr", "mode", "in2", "out"),
        [f"v1 in1 0 {primary}", f"v2 in2 0 {secondary}",
         f"vp pr 0 {priority}", "vm mode 0 5"],
        "rload out 0 100", ["v(out)", "i(vprimaryz0)", "i(vsecondaryz0)"],
    )
    assert out == pytest.approx(expected, abs=0.01)
    assert (first if expected == 5 else second) > 0.03
    assert abs(second if expected == 5 else first) < 1e-5


@pytest.mark.parametrize(("mode_bias", "expected"), [(3.3, 0), (4, 0), (None, 4)])
def test_mux_fallback_depends_on_mode_wiring(mode_bias, expected):
    mode_node = "in1" if mode_bias is None else "mode"
    mode_source = [] if mode_bias is None else [f"vm mode 0 {mode_bias}"]
    out, primary, secondary = solve(
        TPS2116, ("0", "out", "in1", "pr", mode_node, "in2", "out"),
        ["v1 in1 0 4", "v2 in2 0 0", "vp pr 0 0", *mode_source],
        "rload out 0 100", ["v(out)", "i(vprimaryz0)", "i(vsecondaryz0)"],
    )
    assert out == pytest.approx(expected, abs=0.01)
    assert primary == pytest.approx(expected / 100, abs=0.001)
    assert abs(secondary) < 1e-5


@pytest.mark.parametrize(("priority", "expected"), [(0, 5), (2, 0)])
def test_mux_uses_low_mode_truth_table_at_specified_limit(priority, expected):
    out, = solve(
        TPS2116, ("0", "out", "in1", "pr", "mode", "in2", "out"),
        ["v1 in1 0 5", "v2 in2 0 4", f"vp pr 0 {priority}", "vm mode 0 0.35"],
        "rload out 0 100", ["v(out)"],
    )
    assert out == pytest.approx(expected, abs=0.01)


def test_mux_blocks_reverse_current():
    first, second = solve(
        TPS2116, ("0", "out", "in1", "pr", "mode", "in2", "out"),
        ["v1 in1 0 5", "v2 in2 0 4", "vp pr 0 2", "vm mode 0 5",
         "vo out 0 5.5"],
        "rload out 0 1meg", ["i(vprimaryz0)", "i(vsecondaryz0)"],
    )
    assert first >= -1e-5
    assert second >= -1e-5


def test_mux_transient_handover():
    part = Element("U1", "device", ("0", "out", "in1", "pr", "mode", "in2", "out"),
                   dict(TPS2116.DEFAULTS), {})
    deck = "\n".join([
        "priority handover", *TPS2116.emit(part, 0, None),
        "v1 in1 0 5", "v2 in2 0 4", "vm mode 0 5",
        "vp pr 0 pwl(0 2 1m 2 1.01m 0 2m 0)", "rload out 0 100",
        ".control", "tran 1u 2m", "meas tran before find v(out) at=0.5m",
        "meas tran after find v(out) at=1.5m", "quit", ".endc", ".end",
    ])
    result = subprocess.run(["ngspice", "-b"], input=deck, text=True,
                            capture_output=True, check=True)
    values = dict(re.findall(r"(?im)^\s*(before|after)\s*=\s*([-+0-9.e]+)", result.stdout))
    assert float(values["before"]) == pytest.approx(5, abs=0.01)
    assert float(values["after"]) == pytest.approx(4, abs=0.01)


def test_mux_starts_from_current_limited_input():
    part = Element("U1", "device", ("0", "out", "in1", "pr", "mode", "in2", "out"),
                   dict(TPS2116.DEFAULTS), {})
    deck = "\n".join([
        "mux startup", *TPS2116.emit(part, 0, None),
        "v1 src 0 pwl(0 0 1m 0 2m 5 3m 5)", "rsrc src in1 0.25", "v2 in2 0 0",
        "vp pr 0 2", "vm mode 0 5", "cout out 0 22u", "rload out 0 33",
        ".control", "tran 1u 3m", "meas tran settled find v(out) at=2.9m",
        "quit", ".endc", ".end",
    ])
    result = subprocess.run(["ngspice", "-b"], input=deck, text=True,
                            capture_output=True, check=True)
    assert "timestep too small" not in result.stderr.lower(), result.stderr
    match = re.search(r"(?im)^\s*settled\s*=\s*([-+0-9.e]+)", result.stdout)
    assert match and float(match[1]) == pytest.approx(4.96, abs=0.03)


def test_ldo_disabled():
    out, current = solve(
        AP2112, ("vin", "0", "en", "out"),
        ["vi vin 0 5", "ve en 0 0"], "rload out 0 100",
        ["v(out)", "i(voutputz0)"],
    )
    assert abs(out) < 1e-6
    assert abs(current) < 1e-6


def test_ldo_disabled_with_capacitor_only():
    out, current = solve(
        AP2112, ("vin", "0", "en", "out"),
        ["vi vin 0 5", "ve en 0 0"], "cout out 0 2u",
        ["v(out)", "i(voutputz0)"],
    )
    assert abs(out) < 1e-6
    assert abs(current) < 1e-6


def test_ldo_discharges_output_after_disable():
    part = Element("U1", "device", ("vin", "0", "en", "out"), dict(AP2112.DEFAULTS), {})
    deck = "\n".join([
        "LDO disable", *AP2112.emit(part, 0, None),
        "vi vin 0 5", "ve en 0 pwl(0 5 1m 5 1.001m 0 4m 0)", "cout out 0 1u",
        ".control", "tran 1u 4m", "meas tran enabled find v(out) at=0.5m",
        "meas tran discharge find v(out) at=1.061m", "meas tran disabled find v(out) at=4m",
        "quit", ".endc", ".end",
    ])
    result = subprocess.run(["ngspice", "-b"], input=deck, text=True,
                            capture_output=True, check=True)
    values = dict(re.findall(r"(?im)^\s*(enabled|discharge|disabled)\s*=\s*([-+0-9.e]+)", result.stdout))
    assert float(values["enabled"]) == pytest.approx(3.3, abs=0.01)
    assert float(values["discharge"]) == pytest.approx(1.21, abs=0.06)
    assert abs(float(values["disabled"])) < 0.01


@pytest.mark.parametrize(("vin", "load", "expected"), [(5, 100, 3.3), (3.4, 5.5, 3.15)])
def test_ldo_regulation_and_load_dropout(vin, load, expected):
    out, current = solve(
        AP2112, ("vin", "0", "en", "out"),
        [f"vi vin 0 {vin}", "ve en 0 5"], f"rload out 0 {load}",
        ["v(out)", "i(voutputz0)"],
    )
    assert out == pytest.approx(expected, abs=0.04)
    assert current == pytest.approx(out / load, rel=0.02)


@pytest.mark.parametrize("device", [TPS2116, AP2112])
def test_parameter_validation(device):
    device.validate(device.DEFAULTS)
    for value in (0, -1, math.nan, math.inf):
        with pytest.raises(ValueError):
            device.validate({**device.DEFAULTS, next(iter(device.DEFAULTS)): value})
