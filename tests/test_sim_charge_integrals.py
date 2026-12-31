import math
import shutil
import subprocess

import pytest

from tracecad.sim.bench import evaluate
from tracecad.sim.contracts import Assertion
from tracecad.sim.evaluation import judge


def measure(metric, x, y, **options):
    assertion = {"id": "charge", "probe": "i", "metric": metric, "maximum": 1, **options}
    wave = {"axis": "s", "x": x, "traces": [{"name": "i", "unit": "A", "values": y}]}
    return evaluate({"analysis": "tran", "assertions": [assertion]}, wave, [])[0]


@pytest.mark.parametrize(("metric", "expected"), [
    ("net_charge", 100e-6), ("positive_charge", 125e-6), ("reverse_charge", 25e-6),
])
def test_directional_integrals(metric, expected):
    result = measure(metric, [0, 1e-3, 2e-3], [0.1, 0.1, -0.1])
    assert result["value"] == pytest.approx(expected, abs=0)
    assert result["unit"] == "C"
    assert result["window_s"] == pytest.approx([0, 2e-3], abs=0)


@pytest.mark.parametrize(("metric", "expected"), [("excess_charge", 25e-6), ("charge_above", 75e-6)])
def test_threshold_integrals(metric, expected):
    assert measure(metric, [0, 1e-3], [0, 0.2], threshold=0.1)["value"] == pytest.approx(expected, rel=1e-12, abs=0)
    assert measure(metric, [0, 1e-3], [0, 0.2], threshold=0.1, stop=0.4e-3)["value"] == pytest.approx(0, abs=0)


def test_charge_contract():
    base = {"id": "a", "requirement": "r", "probe": "i"}
    assert "positive_direction" not in Assertion(**base, metric="net_charge").model_dump(exclude_none=True)
    with pytest.raises(ValueError):
        Assertion(**base, metric="charge_above")
    with pytest.raises(ValueError):
        Assertion(**base, metric="net_charge", threshold=0)
    with pytest.raises(ValueError):
        Assertion(**base, metric="max", positive_direction="reverse")


def test_reverse_direction_and_interpolated_window():
    x, y = [0, 1e-3, 2e-3], [0.1, 0.1, -0.1]
    assert measure("net_charge", x, y, positive_direction="reverse")["value"] == pytest.approx(-100e-6, abs=0)
    assert measure("positive_charge", x, y, positive_direction="reverse")["value"] == pytest.approx(25e-6, abs=0)
    assert measure("reverse_charge", x, y, positive_direction="reverse")["value"] == pytest.approx(125e-6, abs=0)
    assert measure("net_charge", [0, 1e-3], [0, 0.2], start=0.25e-3, stop=0.75e-3)["value"] == pytest.approx(50e-6, abs=0)


def test_equal_threshold_has_no_charge_above():
    assert measure("charge_above", [0, 1e-3], [0.1, 0.1], threshold=0.1)["value"] == pytest.approx(0, abs=0)


def test_reverse_threshold_and_metadata():
    with pytest.raises(ValueError):
        Assertion(id="a", requirement="r", probe="i", metric="charge_above", threshold=-0.2)
    check = measure("charge_above", [0, 1e-3], [-0.1, -0.1], threshold=0.05, positive_direction="reverse")
    assert check["value"] == pytest.approx(100e-6, abs=0)
    assert check["threshold"] == pytest.approx(0.05, abs=0)
    assert check["positive_direction"] == "reverse"
    assert check["sign_convention"] == "positive into reference reversal (negated probe current)"
    assert check["unit"] == "C"


def test_excess_charge_preserves_one_ulp():
    check = measure("excess_charge", [0, 1], [1.0, math.nextafter(1.0, 2.0)], threshold=1.0)
    assert check["value"] == pytest.approx(1.1102230246251565e-16, abs=0)


@pytest.mark.parametrize(("probe", "direction", "expected"), [
    ({"id": "i", "kind": "current", "source": "s"}, "forward", "+I into source s (+ to - branch)"),
    ({"id": "i", "kind": "current", "source": "s"}, "reverse", "+I delivered out of source s (+ terminal)"),
    ({"id": "i", "kind": "device_current", "ref": "U1", "observable": "path"}, "forward", "+I into U1.path"),
    ({"id": "i", "kind": "device_current", "ref": "U1", "observable": "path"}, "reverse", "+I out of U1.path"),
])
def test_charge_sign_convention_identifies_probe(probe, direction, expected):
    bench = {"analysis": "tran", "probes": [probe], "assertions": [
        {"id": "a", "probe": "i", "metric": "net_charge", "positive_direction": direction}]}
    wave = {"axis": "s", "x": [0, 1], "traces": [{"name": "i", "unit": "A", "values": [1, 1]}]}
    assert evaluate(bench, wave, [])[0]["sign_convention"] == expected


def test_matrix_provenance_keeps_charge_conventions(monkeypatch):
    from types import SimpleNamespace

    from tracecad.sim import matrix

    bench = {"analysis": "tran", "assertions": [
        {"id": "q", "metric": "excess_charge", "probe": "i", "maximum": 1,
         "positive_direction": "reverse", "threshold": 0.1}]}
    wave = {"axis": "s", "engine": "fixture", "version": "1", "x": [0.0, 1.0],
            "traces": [{"name": "i", "unit": "A", "values": [-0.2, -0.2]}]}
    verdict = judge(bench, {"models": {}}, wave)
    solution = SimpleNamespace(checks=lambda: verdict.checks, wave=wave,
                               compiled={}, compiled_sha256="a", waveform_sha256="b")
    monkeypatch.setattr(matrix.service, "solve", lambda *args: solution)
    metrics, _, provenance = matrix.solve_case({}, {})
    assert metrics["q"] == pytest.approx(0.1, abs=0)
    assert provenance["charge_conventions"] == "q:reverse:0.1@0.0..1.0"


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice unavailable")
def test_service_run_source_and_device_current_charge_signs():
    from test_device_protected_path import _design

    from tracecad.sim import service

    design = _design()
    design["components"] = [part for part in design["components"] if part["ref"] in {"U1", "R_FLT"}]
    spec = design["simulation_spec"]
    spec["bindings"] = {ref: binding for ref, binding in spec["bindings"].items() if ref in {"U1", "R_FLT"}}
    spec["requirements"] = {"source": "Source charge", "path": "Path charge"}
    spec["testbenches"] = [{
        "id": "charge", "analysis": "tran", "duration_s": 0.001, "step_s": 2e-6,
        "sources": [{"id": "supply", "net": "VIN", "kind": "dc", "value": 5},
                    {"id": "enable", "net": "EN", "kind": "dc", "value": 3.3},
                    {"id": "pull", "net": "VPULL", "kind": "dc", "value": 3.3}],
        "loads": [{"id": "load", "net": "VOUT", "resistance_ohm": 25}],
        "probes": [{"id": "supply_i", "kind": "current", "source": "supply"},
                   {"id": "path_i", "kind": "device_current", "ref": "U1", "observable": "path"}],
        "assertions": [{"id": name, "requirement": name, "probe": probe, "metric": "net_charge", "maximum": 1}
                       for name, probe in (("source", "supply_i"), ("path", "path_i"))],
    }]
    report = service.run(design, {"bench": "charge"})
    assert report["status"] == "simulated", report
    checks = {check["name"]: check for check in report["checks"]}
    assert checks["source"]["sign_convention"] == "+I into source supply (+ to - branch)"
    assert checks["path"]["sign_convention"] == "+I into U1.path"
    assert checks["source"]["value"] < 0 < checks["path"]["value"]
    assert checks["source"]["value"] == pytest.approx(-checks["path"]["value"], rel=0.01, abs=0)


@pytest.mark.parametrize("case", ["missing", "voltage", "unrecorded", "dc", "single"])
def test_unavailable_measurements_do_not_pass(case):
    assertion = {"id": "a", "probe": "i", "metric": "net_charge", "maximum": 1}
    bench = {"analysis": "tran", "assertions": [assertion]}
    wave = {"axis": "s", "x": [0, 1], "traces": [{"name": "i", "unit": "A", "values": [1, 1]}]}
    if case == "missing":
        wave["traces"] = []
    elif case == "voltage":
        wave["traces"][0]["unit"] = "V"
    elif case == "unrecorded":
        bench["solver"] = {"record_from_s": 0.5}
    elif case == "dc":
        bench["analysis"] = "dc"
    else:
        wave["x"], wave["traces"][0]["values"] = [0], [1]
    result = evaluate(bench, wave, [])[0]
    assert result["status"] == "unknown"
    assert result["detail"] == "measurement unavailable"
    assert "value" not in result


def test_judge_integrates_samples_omitted_from_display():
    x = [index * 1e-6 for index in range(12001)]
    y = [0.0] * len(x)
    # Row 2 is neither an even sample nor an extreme of the first stretch.
    y[1:3] = [2.0, 1.0]
    wave = {"axis": "s", "x": x, "traces": [{"name": "i", "unit": "A", "values": y}]}
    bench = {"analysis": "tran", "assertions": [{"id": "a", "probe": "i", "metric": "positive_charge", "minimum": 0}]}
    verdict = judge(bench, {"models": {}}, wave)
    assert x[2] not in verdict.wave["x"]
    displayed = evaluate(bench, verdict.wave, [])[0]["value"]
    assert displayed != pytest.approx(3e-6, abs=0)
    assert verdict.checks[0]["value"] == pytest.approx(3e-6, abs=0)


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice unavailable")
def test_ngspice_isolated_capacitor_and_reverse_path(tmp_path):
    deck = tmp_path / "charge.cir"
    data = tmp_path / "wave.dat"
    deck.write_text(f"""Charge paths
C1 cap 0 1u ic=1
Riso cap iso 1e12
Viso iso 0 0
Rpath cap path 1k
Vpath path 0 0
.control
set wr_singlescale
tran 10u 2m uic
wrdata {data} v(cap) i(Viso) i(Vpath)
quit
.endc
.end
""")
    subprocess.run(["ngspice", "-b", str(deck)], check=True, capture_output=True, text=True)
    rows = [[float(value) for value in line.split()] for line in data.read_text().splitlines()]
    x = [row[0] for row in rows]
    voltage = [row[1] for row in rows]
    isolated = [row[2] for row in rows]
    conducting = [row[3] for row in rows]
    assert voltage[-1] > 0.1
    assert abs(measure("net_charge", x, isolated)["value"]) < 2e-12
    reverse = measure("reverse_charge", x, conducting, positive_direction="reverse")
    assert reverse["value"] == pytest.approx(1e-6 * (1 - voltage[-1]), rel=0.01, abs=0)


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice unavailable")
def test_service_run_distinguishes_isolated_capacitor_from_conducting_reverse_path():
    from tracecad.sim import service

    design = {
        "name": "cap-reverse-paths",
        "components": [
            {"ref": "C_ISO", "value": "1uF", "footprint": "Capacitor_SMD:C_0603", "pins": {"1": "ISO", "2": "GND"}},
            {"ref": "S_ISO", "value": "SW", "footprint": "Package_TO_SOT_SMD:SOT-23-5",
             "pins": {"1": "ISO", "2": "SRC_ISO", "3": "CTRL", "4": "GND"}},
            {"ref": "C_REV", "value": "1uF", "footprint": "Capacitor_SMD:C_0603", "pins": {"1": "REV", "2": "GND"}},
            {"ref": "R_REV", "value": "1k", "footprint": "Resistor_SMD:R_0603", "pins": {"1": "REV", "2": "SRC_REV"}},
        ],
        "simulation_spec": {
            "version": 1,
            "ground": "GND",
            "bindings": {
                "C_ISO": {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}},
                "S_ISO": {"model": "switch", "pin_map": {"p": "1", "n": "2", "cp": "3", "cn": "4"},
                          "parameters": {"ron": 1.0, "roff": 1e9, "vt": 2.5, "vh": 0.0}},
                "C_REV": {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}},
                "R_REV": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
            },
            "requirements": {"q": "Distinguish isolated residual voltage from conducting reverse flow"},
            "testbenches": [{
                "id": "reverse",
                "analysis": "tran",
                "duration_s": 2e-3,
                "step_s": 1e-5,
                "initial_v": {"ISO": 1.0, "REV": 1.0},
                "sources": [
                    {"id": "ctrl", "net": "CTRL", "kind": "dc", "value": 0.0},
                    {"id": "sink_iso", "net": "SRC_ISO", "kind": "dc", "value": 0.0},
                    {"id": "sink_rev", "net": "SRC_REV", "kind": "dc", "value": 0.0},
                ],
                "probes": [
                    {"id": "v_iso", "kind": "voltage", "net": "ISO"},
                    {"id": "v_rev", "kind": "voltage", "net": "REV"},
                    {"id": "i_iso", "kind": "current", "source": "sink_iso"},
                    {"id": "i_rev", "kind": "current", "source": "sink_rev"},
                ],
                "assertions": [
                    {"id": "iso_v_end", "requirement": "q", "probe": "v_iso", "metric": "last", "minimum": 0.9},
                    {"id": "iso_q", "requirement": "q", "probe": "i_iso", "metric": "net_charge", "maximum": 1e-8},
                    {"id": "rev_q", "requirement": "q", "probe": "i_rev", "metric": "reverse_charge",
                     "positive_direction": "reverse", "minimum": 1e-7},
                ],
            }],
        },
    }
    report = service.run(design, {"bench": "reverse"})
    assert report["status"] == "simulated", report
    checks = {check["name"]: check for check in report["checks"]}
    assert checks["iso_v_end"]["status"] == "pass"
    assert checks["iso_q"]["status"] == "pass"
    assert abs(checks["iso_q"]["value"]) < 1e-11
    assert checks["rev_q"]["status"] == "pass"
    v_rev_end = next(trace["values"][-1] for trace in report["traces"] if trace["name"] == "v_rev")
    assert checks["rev_q"]["value"] == pytest.approx(1e-6 * (1.0 - v_rev_end), rel=0.01, abs=0)
