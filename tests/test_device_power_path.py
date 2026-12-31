"""Independent ngspice checks for the exploratory power-path models."""

import hashlib
import math
import re
import subprocess

import pytest

from tracecad.sim.connectivity import Element
from tracecad.sim.devices.power_path import AP2112, TPS2116, PowerMux


def mux(version, nodes=("0", "out", "in1", "pr", "mode", "in2", "out")):
    parameters = TPS2116.VERSIONS[version].get("parameters", TPS2116.DEFAULTS)
    return Element("U1", "device", nodes, dict(parameters), {"version": version})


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


@pytest.mark.parametrize(("mode_bias", "expected"), [(3.3, 0), (4, 0), (None, 0)])
def test_mux_low_priority_does_not_select_unavailable_secondary(mode_bias, expected):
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
    first, second, source_first, source_second = solve(
        TPS2116, ("0", "out", "in1", "pr", "mode", "in2", "out"),
        ["v1 in1 0 5", "v2 in2 0 4", "vp pr 0 2", "vm mode 0 5",
         "vo out 0 5.5"],
        "rload out 0 1meg", ["i(vprimaryz0)", "i(vsecondaryz0)", "i(v1)", "i(v2)"],
    )
    assert first >= -1e-5
    assert second >= -1e-5
    assert source_first < 1e-5
    assert source_second < 1e-5
    out, primary = solve(
        TPS2116, ("0", "out", "in1", "pr", "mode", "in2", "out"),
        ["v1 in1 0 5", "v2 in2 0 4", "vp pr 0 2", "vm mode 0 5"],
        "rload out 0 100", ["v(out)", "i(vprimaryz0)"],
    )
    assert out > 4.0
    assert primary > 0.04


@pytest.mark.parametrize("version", ["1", "2"])
def test_mux_transient_handover(version):
    deck = "\n".join([
        "priority handover", *TPS2116.emit(mux(version), 0, None),
        "v1 in1 0 5", "v2 in2 0 4", "vm mode 0 5",
        "vp pr 0 pwl(0 2 1m 2 1.01m 0 2m 0)", "rload out 0 100",
        ".control", "tran 1u 2m", "meas tran before find v(out) at=0.5m",
        "meas tran early find v(out) at=1.06m", "meas tran after find v(out) at=1.5m",
        "quit", ".endc", ".end",
    ])
    result = subprocess.run(["ngspice", "-b"], input=deck, text=True,
                            capture_output=True, check=True)
    values = dict(re.findall(r"(?im)^\s*(before|early|after)\s*=\s*([-+0-9.e]+)", result.stdout))
    assert float(values["before"]) == pytest.approx(5, abs=0.01)
    assert float(values["early"]) == pytest.approx(4, abs=0.01)
    assert float(values["after"]) == pytest.approx(4, abs=0.01)


@pytest.mark.parametrize(("version", "stop_ms"), [("1", 3), ("2", 6), ("3", 6)])
def test_mux_starts_from_current_limited_input(version, stop_ms):
    """Version 2 adds the soft start and version 3 the turn-on delay ahead of it."""
    deck = "\n".join([
        "mux startup", *TPS2116.emit(mux(version), 0, None),
        f"v1 src 0 pwl(0 0 1m 0 2m 5 {stop_ms}m 5)", "rsrc src in1 0.25", "v2 in2 0 0",
        "vp pr 0 2", "vm mode 0 5", "cout out 0 22u", "rload out 0 33",
        ".control", f"tran 1u {stop_ms}m", f"meas tran settled find v(out) at={stop_ms - 0.1}m",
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


@pytest.mark.parametrize("device", [TPS2116, AP2112, PowerMux])
def test_parameter_validation(device):
    device.validate(device.DEFAULTS)
    for name in device.DEFAULTS:
        for value in (0, -1, math.nan, math.inf, True, "1"):
            with pytest.raises(ValueError):
                device.validate({**device.DEFAULTS, name: value})
    with pytest.raises(ValueError):
        device.validate({**device.DEFAULTS, "unknown": 1.0})


@pytest.mark.parametrize(("device", "name", "value", "limit"), [
    (TPS2116, "reverse_release", 0.042, "reverse_blocking"),
    (TPS2116, "uvlo_hysteresis", 1.0, "uvlo"),
    (PowerMux, "priority_hysteresis", 1.0, "priority_reference"),
    (PowerMux, "mode_low", 1.0, "mode_high"),
])
def test_mux_thresholds_have_to_be_in_order(device, name, value, limit):
    for just_below in (value, math.nextafter(value, 0)):
        with pytest.raises(ValueError, match=f"{name} must be at least 0.1 mV below {limit}"):
            device.validate({**device.DEFAULTS, limit: value, name: just_below})
    device.validate({**device.DEFAULTS, limit: value, name: value - 1e-4})


def test_generic_mux_rejects_a_ramp_that_starts_before_the_input():
    with pytest.raises(ValueError, match="startup_rise"):
        PowerMux.validate({**PowerMux.DEFAULTS, "startup_delay": 1e-4, "startup_rise": 1e-3})


@pytest.mark.parametrize("device", [TPS2116, PowerMux])
def test_mux_has_no_fault_modes(device):
    nodes = ("0", "out", "in1", "pr", "mode", "in2", "out")[:len(device.TERMINALS)]
    with pytest.raises(ValueError, match="fault"):
        device.emit(Element("U1", "device", nodes, dict(device.DEFAULTS), {}), 0, "short")


@pytest.mark.parametrize("version", ["1", "2"])
def test_earlier_mux_versions_keep_their_parameters(version):
    TPS2116.validate(TPS2116.VERSIONS[version]["parameters"])
    with pytest.raises(ValueError, match="parameters"):
        TPS2116.emit(Element("U1", "device", mux(version).nodes, dict(TPS2116.DEFAULTS), {"version": version}), 0, None)


@pytest.mark.parametrize(("version", "nodes", "digest"), [
    ("1", ("0", "out", "in1", "pr", "mode", "in2", "out"), "f56d1e2c2754fc4ef7189afcd1a78b2e40752b59f78114ec9be7f4c3235104b5"),
    ("1", ("gnd", "out", "in1", "pr", "in1", "in2", "pad"), "557ab239cdeb16683b4fb861a404cf5d292e827d48b14f9966097497412ea7bc"),
    ("2", ("0", "out", "in1", "pr", "mode", "in2", "out"), "240ba091b46492f6578732711ebabe1836b706d162792a962dd463b7499893ed"),
    ("2", ("gnd", "out", "in1", "pr", "in1", "in2", "pad"), "604e799fcc059bf851f9c8b09d50c8fe02ad84b8140613ddcaf3eeea771d1b73"),
])
def test_earlier_mux_versions_emit_the_same_text(version, nodes, digest):
    """Hashes of commit 013cc2e, so saved designs keep reproducing their results."""
    lines = TPS2116.emit(mux(version, nodes), 3, None)
    assert hashlib.sha256("\n".join(lines).encode()).hexdigest() == digest


def test_mux_defaults_are_the_typical_values_of_its_sources():
    characterization = TPS2116.VERSIONS["3"]["characterization"]
    typical = {name: fact["typ"] for name, fact in characterization["facts"].items()}
    typical |= {name: assumption["nominal"] for name, assumption in characterization["assumptions"].items()}
    assert TPS2116.DEFAULTS.items() <= typical.items()
    for name, fact in characterization["facts"].items():
        bounds = [fact[key] for key in ("min", "typ", "max") if fact[key] is not None]
        assert bounds == sorted(bounds), name
        assert "SLVSFG1A" in fact["source"], name


def test_mux_input_margins_are_assumptions_not_datasheet_limits():
    """SLVSFG1A uses them as test conditions, and TI's forum only quotes approximate values."""
    characterization = TPS2116.VERSIONS["3"]["characterization"]
    margins = {"input1_margin", "input2_margin"}
    assert margins <= characterization["assumptions"].keys()
    assert not margins & characterization["facts"].keys()


@pytest.mark.parametrize(("vin", "rise_ms"), [(1.8, 0.9), (3.3, 1.3), (5.0, 1.7)])
def test_v2_mux_soft_start_matches_typical_output_rise(vin, rise_ms):
    deck = "\n".join([
        "mux cold start", *TPS2116.emit(mux("2"), 0, None),
        f"v1 in1 0 pwl(0 0 1m 0 1.001m {vin})", "v2 in2 0 0", "vp pr 0 2", "vm mode 0 5",
        "cout out 0 10u", "rload out 0 100",
        ".control", "tran 1u 5m",
        f"meas tran rise_time trig v(out) val={0.1 * vin} rise=1 targ v(out) val={0.9 * vin} rise=1",
        "quit", ".endc", ".end",
    ])
    result = subprocess.run(["ngspice", "-b"], input=deck, text=True, capture_output=True, check=True)
    rise = re.search(r"(?im)^rise_time\s*=\s*([-+0-9.e]+)", result.stdout)
    assert rise and float(rise[1]) == pytest.approx(rise_ms / 1000, rel=0.05)


def test_v2_mux_soft_start_limits_inrush_into_heavy_load():
    deck = "\n".join([
        "mux loaded cold start with settled source", *TPS2116.emit(mux("2"), 0, None),
        "v1 src 0 3.3", "rsrc src in1 0.2", "cin in1 0 160u", "v2 in2 0 0", "vm mode 0 5",
        "vp pr 0 pwl(0 0 1m 0 1.001m 2)", "cout out 0 110u", "rload out 0 6.6",
        ".control", "tran 1u 5m", "meas tran peak_input max i(vprimaryz0)",
        "meas tran settled find v(out) at=4m", "quit", ".endc", ".end",
    ])
    result = subprocess.run(["ngspice", "-b"], input=deck, text=True, capture_output=True, check=True)
    values = dict(re.findall(r"(?im)^\s*(peak_input|settled)\s*=\s*([-+0-9.e]+)", result.stdout))
    assert float(values["settled"]) >= 3.0
    assert 0.5 < float(values["peak_input"]) < 1.0
