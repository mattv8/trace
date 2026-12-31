"""Contract and ngspice transient checks for the generic protected power path."""

import math
import shutil

import pytest

from tracecad.sim import devices, models, service
from tracecad.sim.devices.protected_path import ProtectedPowerPath

DEFAULTS = {
    "on_resistance": 0.05,
    "uvlo": 2.8,
    "uvlo_hysteresis": 0.15,
    "en_threshold": 1.2,
    "en_hysteresis": 0.1,
    "startup_delay_s": 1e-4,
    "output_slew_v_per_s": 5000.0,
    "forward_limit_a": 1.0,
    "limit_response_s": 1e-5,
    "fault_blanking_s": 5e-4,
    "reverse_trip_v": 0.04,
    "reverse_release_v": 0.015,
    "reverse_delay_s": 2e-6,
    "off_leakage_ohm": 1e7,
    "off_discharge_ohm": 0.0,
    "recovery": 0.0,
    "retry_cool_s": 2e-3,
    "rearm_v": 0.8,
}

STATE_CODES = {
    0: "off", 1: "slewing", 2: "on", 3: "limiting",
    4: "reverse_blocked", 5: "fault_latched", 6: "retry_wait",
}
STATE_UNITS = {
    "state": "",
    "limiting": "",
    "reverse_blocked": "",
    "fault_latched": "",
    "retry_wait": "",
}

_HAS_NGSPICE = shutil.which("ngspice") is not None


def _design(params: dict | None = None, *, reversed_parts: bool = False) -> dict:
    components = [
        {"ref": "U1", "value": "PROT", "footprint": "Package_TO_SOT_SMD:SOT-23-5",
         "pins": {"1": "VIN", "2": "VOUT", "3": "EN", "4": "GND", "5": "FLT"}},
        {"ref": "C_UP", "value": "359.95nF", "footprint": "Capacitor_SMD:C_0603",
         "pins": {"1": "VIN", "2": "GND"}},
        {"ref": "R_DAMP", "value": "1", "footprint": "Resistor_SMD:R_0603",
         "pins": {"1": "VIN", "2": "DAMP"}},
        {"ref": "C_DAMP", "value": "6.9uF", "footprint": "Capacitor_SMD:C_0805",
         "pins": {"1": "DAMP", "2": "GND"}},
        {"ref": "C_OUT", "value": "10uF", "footprint": "Capacitor_SMD:C_0805",
         "pins": {"1": "VOUT", "2": "GND"}},
        {"ref": "R_FLT", "value": "10k", "footprint": "Resistor_SMD:R_0603",
         "pins": {"1": "FLT", "2": "VPULL"}},
    ]
    if reversed_parts:
        components.reverse()
    bindings = {
        "U1": {
            "model": "protected_path",
            "pin_map": {"in": "1", "out": "2", "en": "3", "gnd": "4", "flt": "5"},
            "parameters": {**DEFAULTS, **(params or {})},
        },
        "C_UP": {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}},
        "R_DAMP": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
        "C_DAMP": {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}},
        "C_OUT": {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}},
        "R_FLT": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
    }
    return {
        "components": components,
        "simulation_spec": {
            "version": 1,
            "ground": "GND",
            "bindings": bindings,
            "requirements": {},
            "testbenches": [],
        },
    }


def _run_bench(design: dict, bench: dict) -> tuple[list[float], dict[str, list[float]]]:
    spec = {**design["simulation_spec"], "testbenches": [bench]}
    result = service.run({**design, "simulation_spec": spec}, {"bench": bench["id"], "corner": "nominal"})
    assert result["status"] == "simulated", f"simulation failed: {result.get('limitations')}"
    traces = {trace["name"]: trace["values"] for trace in result["traces"]}
    return result["x"], traces


def _base_probes() -> list[dict]:
    return [
        {"id": "vin", "kind": "voltage", "net": "VIN"},
        {"id": "vout", "kind": "voltage", "net": "VOUT"},
        {"id": "flt", "kind": "voltage", "net": "FLT"},
        {"id": "ipath", "kind": "device_current", "ref": "U1", "observable": "path"},
        {"id": "state", "kind": "device_state", "ref": "U1", "observable": "state"},
        {"id": "limiting", "kind": "device_state", "ref": "U1", "observable": "limiting"},
        {"id": "revblk", "kind": "device_state", "ref": "U1", "observable": "reverse_blocked"},
        {"id": "latched", "kind": "device_state", "ref": "U1", "observable": "fault_latched"},
        {"id": "retry", "kind": "device_state", "ref": "U1", "observable": "retry_wait"},
    ]


def test_device_manifest_exposes_only_the_generic_model():
    assert "protected_path" in devices.DEVICES
    model = devices.describe("protected_path")
    assert model["terminals"] == ["in", "out", "en", "gnd", "flt"]
    assert model["currents"] == ["path"]
    assert model["faults"] == []
    assert model["states"] == STATE_UNITS
    assert model["state_codes"] == STATE_CODES
    assert ProtectedPowerPath.STATE_CODES == STATE_CODES
    assert model["parameters"] == DEFAULTS
    assert model["mpn"] == ""
    assert model["verified"] is False
    assert model["qualification_eligible"] is False
    assert devices.start_facts("protected_path").feeds == ((("in",), "out"),)
    inspected = models.inspect("protected_path")
    assert inspected["digest"] == "116fd644c2699aaf76be9f729b13fd8f8d31dffd827125a4f6656fa7d36d3caf"
    assert inspected["verified"] is False
    assert inspected["qualification_eligible"] is False
    assert any("exploratory" in note.lower() for note in inspected["limitations"])


@pytest.mark.parametrize(
    ("change", "value"),
    [
        ("uvlo_hysteresis", 2.8),
        ("en_hysteresis", 1.2),
        ("reverse_release_v", 0.04),
        ("off_discharge_ohm", 0.5),
        ("recovery", 0.5),
        ("on_resistance", math.nan),
        ("forward_limit_a", True),
    ],
)
def test_invalid_parameters_are_rejected(change, value):
    with pytest.raises(ValueError):
        ProtectedPowerPath.validate({**DEFAULTS, change: value})


@pytest.mark.parametrize("value", [0.0, 1.0])
def test_recovery_modes_are_valid(value):
    ProtectedPowerPath.validate({**DEFAULTS, "recovery": value})


@pytest.mark.skipif(not _HAS_NGSPICE, reason="ngspice unavailable")
@pytest.mark.parametrize("method", ["trap", "gear"])
def test_live_insert_rings_upstream_while_output_slews_smoothly(method):
    design = _design({"startup_delay_s": 50e-6, "output_slew_v_per_s": 10_000.0})
    live_bench = {
        "id": "live_insert",
        "analysis": "tran",
        "duration_s": 1.0e-3,
        "step_s": 2e-6,
        "solver": {"method": method, "max_step_s": 2e-6},
        "initial_v": {"VIN": 0.0, "DAMP": 0.0, "VOUT": 0.0},
        "sources": [
            {
                "id": "vsrc", "net": "VIN", "kind": "dc", "value": 5.25,
                "resistance_ohm": 0.04, "inductance_h": 50e-9,
                "contact": {"closed_s": [[10e-6, 1.0e-3]], "closed_ohm": 1e-3, "open_ohm": 1e9, "transition_s": 100e-9},
            },
            {"id": "ven", "net": "EN", "kind": "dc", "value": 3.3},
            {"id": "vpull", "net": "VPULL", "kind": "dc", "value": 3.3},
        ],
        "loads": [{"id": "rload", "net": "VOUT", "resistance_ohm": 25.0}],
        "probes": _base_probes(),
    }
    ramp_bench = {
        **live_bench,
        "id": "ramp_start",
        "sources": [
            {
                "id": "vsrc", "net": "VIN", "kind": "pwl", "value": 0.0,
                "points": [[0.0, 0.0], [200e-6, 5.25], [1.0e-3, 5.25]],
                "resistance_ohm": 0.04, "inductance_h": 50e-9,
            },
            {"id": "ven", "net": "EN", "kind": "dc", "value": 3.3},
            {"id": "vpull", "net": "VPULL", "kind": "dc", "value": 3.3},
        ],
    }
    _, live = _run_bench(design, live_bench)
    _, ramp = _run_bench(design, ramp_bench)
    assert max(live["vin"]) > 6.0
    assert max(ramp["vin"]) < 5.4
    assert max(live["vout"]) < 5.35
    assert live["vout"][-1] == pytest.approx(5.2, rel=0.05, abs=0)
    assert 2 in [round(s) for s in live["state"][-10:]]


@pytest.mark.skipif(not _HAS_NGSPICE, reason="ngspice unavailable")
def test_interrupt_reclose_and_reverse_hold_up_block_backfeed():
    design = _design({
        "startup_delay_s": 80e-6,
        "output_slew_v_per_s": 20_000.0,
        "reverse_trip_v": 0.04,
        "reverse_release_v": 0.015,
        "reverse_delay_s": 5e-6,
        "rearm_v": 0.8,
        "off_leakage_ohm": 1e6,
    })
    bench = {
        "id": "reverse_hold",
        "analysis": "tran",
        "duration_s": 1.2e-3,
        "step_s": 5e-6,
        "solver": {"method": "gear", "max_step_s": 2e-6},
        "initial_v": {"VIN": 0.0, "DAMP": 0.0, "VOUT": 3.5},
        "sources": [
            {
                "id": "vsrc", "net": "VIN", "kind": "pwl", "value": 0.0,
                "points": [
                    [0.0, 5.0], [200e-6, 5.0], [205e-6, 1.0],
                    [500e-6, 1.0], [505e-6, 5.0], [1.2e-3, 5.0],
                ],
                "resistance_ohm": 0.05,
            },
            {
                "id": "vhold", "net": "VOUT", "kind": "dc", "value": 4.0,
                "resistance_ohm": 0.2,
                "contact": {"closed_s": [[180e-6, 480e-6]], "closed_ohm": 0.05, "open_ohm": 1e9, "transition_s": 1e-6},
            },
            {"id": "ven", "net": "EN", "kind": "dc", "value": 3.3},
            {"id": "vpull", "net": "VPULL", "kind": "dc", "value": 3.3},
        ],
        "loads": [{"id": "rload", "net": "VOUT", "resistance_ohm": 50.0}],
        "probes": _base_probes(),
    }
    times, traces = _run_bench(design, bench)
    during_block = [i for i, t in enumerate(times) if 260e-6 <= t <= 460e-6]
    assert during_block
    assert any(round(traces["state"][i]) == 4 for i in during_block)
    assert max(abs(traces["ipath"][i]) for i in during_block) < 1e-4
    after_replug = [i for i, t in enumerate(times) if t >= 900e-6]
    assert after_replug
    assert traces["vout"][-1] > 4.7
    assert round(traces["revblk"][-1]) == 0


@pytest.mark.skipif(not _HAS_NGSPICE, reason="ngspice unavailable")
@pytest.mark.parametrize("recovery", [0.0, 1.0])
@pytest.mark.parametrize(("method", "reltol", "reversed_parts"), [
    ("trap", 1e-3, False),
    ("gear", 1e-4, True),
])
def test_output_short_latch_and_auto_retry(recovery, method, reltol, reversed_parts):
    design = _design({
        "startup_delay_s": 20e-6,
        "output_slew_v_per_s": 100_000.0,
        "forward_limit_a": 1.0,
        "limit_response_s": 10e-6,
        "fault_blanking_s": 100e-6,
        "recovery": recovery,
        "retry_cool_s": 300e-6,
    }, reversed_parts=reversed_parts)
    en_points = (
        [[0.0, 3.3], [700e-6, 3.3], [705e-6, 0.0], [760e-6, 0.0], [765e-6, 3.3], [1.4e-3, 3.3]]
        if recovery == 0.0
        else [[0.0, 3.3], [1.4e-3, 3.3]]
    )
    bench = {
        "id": "short_fault",
        "analysis": "tran",
        "duration_s": 1.4e-3,
        "step_s": 5e-6,
        "solver": {"method": method, "reltol": reltol, "max_step_s": 2e-6},
        "initial_v": {"VIN": 5.0, "DAMP": 5.0, "VOUT": 0.0},
        "sources": [
            {"id": "vsrc", "net": "VIN", "kind": "dc", "value": 5.0, "resistance_ohm": 0.05},
            {"id": "ven", "net": "EN", "kind": "pwl", "value": 3.3, "points": en_points},
            {"id": "vpull", "net": "VPULL", "kind": "dc", "value": 3.3},
            {
                "id": "vshort", "net": "VOUT", "kind": "dc", "value": 0.0, "resistance_ohm": 0.05,
                "contact": {"closed_s": [[150e-6, 400e-6]], "closed_ohm": 0.05, "open_ohm": 1e9, "transition_s": 1e-6},
            },
        ],
        "loads": [{"id": "rload", "net": "VOUT", "resistance_ohm": 20.0}],
        "probes": _base_probes(),
    }
    times, traces = _run_bench(design, bench)
    short_window = [i for i, t in enumerate(times) if 150e-6 <= t <= 220e-6]
    assert max(traces["ipath"][i] for i in short_window) > 1.2
    assert any(traces["flt"][i] < 0.5 for i in short_window)

    after_clear_before_en = [i for i, t in enumerate(times) if 480e-6 <= t <= 650e-6]
    if recovery == 0.0:
        assert all(round(traces["state"][i]) == 5 for i in after_clear_before_en)
        assert all(traces["vout"][i] < 0.2 for i in after_clear_before_en)
        assert traces["vout"][-1] > 4.5
    else:
        assert any(round(traces["state"][i]) == 6 for i, t in enumerate(times) if 250e-6 <= t <= 650e-6)
        assert traces["vout"][-1] > 4.5


@pytest.mark.skipif(not _HAS_NGSPICE, reason="ngspice unavailable")
def test_short_peak_converges_under_finer_solver_steps():
    design = _design({
        "startup_delay_s": 20e-6,
        "output_slew_v_per_s": 100_000.0,
        "forward_limit_a": 1.0,
        "limit_response_s": 10e-6,
        "fault_blanking_s": 200e-6,
        "recovery": 0.0,
    })
    peaks = []
    for max_step in (4e-6, 2e-6, 1e-6):
        bench = {
            "id": "peak_conv",
            "analysis": "tran",
            "duration_s": 220e-6,
            "step_s": max_step,
            "solver": {"method": "gear", "reltol": 1e-4, "max_step_s": max_step},
            "initial_v": {"VIN": 5.0, "DAMP": 5.0, "VOUT": 0.0},
            "sources": [
                {"id": "vsrc", "net": "VIN", "kind": "dc", "value": 5.0, "resistance_ohm": 0.05},
                {"id": "ven", "net": "EN", "kind": "dc", "value": 3.3},
                {"id": "vpull", "net": "VPULL", "kind": "dc", "value": 3.3},
                {
                    "id": "vshort", "net": "VOUT", "kind": "dc", "value": 0.0, "resistance_ohm": 0.05,
                    "contact": {"closed_s": [[120e-6, 210e-6]], "closed_ohm": 0.05, "open_ohm": 1e9, "transition_s": 1e-6},
                },
            ],
            "loads": [{"id": "rload", "net": "VOUT", "resistance_ohm": 20.0}],
            "probes": _base_probes(),
        }
        _, traces = _run_bench(design, bench)
        peaks.append(max(traces["ipath"]))
        assert max(traces["vout"]) > 1.0
        assert peaks[-1] > 0.1
    assert abs(peaks[2] - peaks[1]) < 0.25
    assert abs(peaks[2] - peaks[1]) <= abs(peaks[1] - peaks[0]) + 0.05


def _settled_bench(resistance: float) -> dict:
    return {
        "id": "settled", "analysis": "tran", "duration_s": 300e-6, "step_s": 1e-6,
        "solver": {"method": "gear", "max_step_s": 1e-6},
        "sources": [
            {"id": "vsrc", "net": "VIN", "kind": "dc", "value": 5.0, "resistance_ohm": 0.05},
            {"id": "ven", "net": "EN", "kind": "dc", "value": 3.3},
            {"id": "vpull", "net": "VPULL", "kind": "dc", "value": 3.3},
        ],
        "loads": [{"id": "rload", "net": "VOUT", "resistance_ohm": resistance}],
        "probes": _base_probes(),
    }


@pytest.mark.skipif(not _HAS_NGSPICE, reason="ngspice unavailable")
@pytest.mark.parametrize("resistance", [2.0, 10.0, 25.0, 1000.0])
@pytest.mark.parametrize("inductive", [False, True])
def test_settled_start_converges(resistance, inductive):
    bench = _settled_bench(resistance)
    if inductive:
        bench["initial_v"] = {"VIN": 5.0}
        bench["sources"][0]["inductance_h"] = 1e-6
    _, traces = _run_bench(_design(), bench)
    assert traces["vout"][0] > 1.8
    assert traces["vout"][-1] > 1.8
    if resistance > 2:
        assert round(traces["state"][-1]) == 2


@pytest.mark.skipif(not _HAS_NGSPICE, reason="ngspice unavailable")
def test_settled_start_with_discharge_enabled():
    _, traces = _run_bench(_design({"off_discharge_ohm": 100.0}), _settled_bench(25.0))
    assert traces["vout"][-1] > 4.9


@pytest.mark.skipif(not _HAS_NGSPICE, reason="ngspice unavailable")
def test_running_path_tracks_dip_surge_and_ripple():
    bench = _settled_bench(25.0)
    bench["duration_s"] = 250e-6
    points = [[0, 5], [20e-6, 5], [20.1e-6, 4.5], [21.1e-6, 4.5], [21.2e-6, 5],
              [40e-6, 5], [40.1e-6, 6.5], [60.1e-6, 6.5], [60.2e-6, 5]]
    points += [[(70 + 5 * i) * 1e-6, 5.1 if i % 2 == 0 else 4.9] for i in range(35)]
    points.append([250e-6, 5.0])
    bench["sources"][0].update(kind="pwl", points=points)
    times, traces = _run_bench(_design(), bench)
    dip = [i for i, t in enumerate(times) if 20.3e-6 <= t <= 21e-6]
    surge = [i for i, t in enumerate(times) if 55e-6 <= t <= 60e-6]
    ripple = [i for i, t in enumerate(times) if 100e-6 <= t <= 230e-6]
    assert dip and surge and ripple
    assert all(round(traces["state"][i]) == 2 for i in dip + ripple)
    assert max(traces["vout"][i] for i in surge) > 6.0
    assert 4.9 < sum(traces["vout"][i] for i in ripple) / len(ripple) < 5.1


@pytest.mark.skipif(not _HAS_NGSPICE, reason="ngspice unavailable")
@pytest.mark.parametrize("method", ["trap", "gear"])
def test_sustained_slight_overload_latches(method):
    bench = _settled_bench(4.85)
    bench["solver"]["method"] = method
    times, traces = _run_bench(_design({"fault_blanking_s": 100e-6}), bench)
    before_fault = [i for i, t in enumerate(times) if 20e-6 <= t <= 80e-6]
    assert before_fault
    assert any(round(traces["limiting"][i]) == 1 and traces["flt"][i] < 0.5 for i in before_fault)
    assert round(traces["latched"][-1]) == 1


@pytest.mark.skipif(not _HAS_NGSPICE, reason="ngspice unavailable")
def test_discharge_when_enable_falls():
    bench = _settled_bench(1000.0)
    bench["duration_s"] = 5e-3
    bench["step_s"] = 10e-6
    bench["solver"]["max_step_s"] = 10e-6
    bench["sources"][1].update(
        kind="pwl", points=[[0, 3.3], [100e-6, 3.3], [101e-6, 0], [5e-3, 0]],
    )
    _, traces = _run_bench(_design({"off_discharge_ohm": 100.0}), bench)
    assert traces["vout"][0] > 4.9
    assert traces["vout"][-1] < 0.2


def _window(times: list[float], start: float, end: float) -> list[int]:
    indices = [i for i, time in enumerate(times) if start <= time <= end]
    assert indices
    return indices


@pytest.mark.skipif(not _HAS_NGSPICE, reason="ngspice unavailable")
@pytest.mark.parametrize("method", ["trap", "gear"])
def test_brief_overload_releases_without_latching(method):
    bench = _settled_bench(1000.0)
    bench["solver"].update(method=method, max_step_s=0.1e-6)
    bench["step_s"] = 0.1e-6
    bench["loads"] = [{
        "id": "demand", "net": "VOUT",
        "current": {"kind": "pwl", "value": 0.97, "knee_v": 0.2, "points": [
            [0, 0.97], [50e-6, 0.97], [50.05e-6, 1.05],
            [52.05e-6, 1.05], [52.1e-6, 0.97], [300e-6, 0.97],
        ]},
    }]
    times, traces = _run_bench(_design({"fault_blanking_s": 100e-6}), bench)
    spike = _window(times, 50.5e-6, 52e-6)
    after = _window(times, 100e-6, 290e-6)
    assert any(round(traces["limiting"][i]) == 1 for i in spike)
    assert any(traces["flt"][i] < 0.5 for i in spike)
    assert all(round(traces["latched"][i]) == 0 for i in range(len(times)))
    assert all(round(traces["limiting"][i]) == 0 and traces["flt"][i] > 3 for i in after)
    assert traces["ipath"][-1] == pytest.approx(0.97, abs=0.01)


@pytest.mark.skipif(not _HAS_NGSPICE, reason="ngspice unavailable")
@pytest.mark.parametrize("method", ["trap", "gear"])
def test_inductive_short_turnoff_does_not_clear_fault(method):
    design = _design({"fault_blanking_s": 40e-6, "limit_response_s": 5e-6})
    design["components"][1]["value"] = "100nF"
    bench = _settled_bench(25)
    bench["solver"].update(method=method, max_step_s=0.2e-6)
    bench["sources"][0]["inductance_h"] = 1e-6
    bench["sources"].append({
        "id": "short", "net": "VOUT", "kind": "dc", "value": 0, "resistance_ohm": 0.05,
        "contact": {"closed_s": [[50e-6, 200e-6]], "closed_ohm": 0.05, "open_ohm": 1e9, "transition_s": 0.1e-6},
    })
    times, traces = _run_bench(design, bench)
    turnoff = _window(times, 85e-6, 140e-6)
    latched = _window(times, 140e-6, 290e-6)
    assert max(traces["vin"][i] for i in turnoff) > 5.1
    assert all(round(traces["latched"][i]) == 1 for i in latched)
    assert all(round(traces["state"][i]) == 5 for i in latched)


@pytest.mark.skipif(not _HAS_NGSPICE, reason="ngspice unavailable")
def test_reverse_delay_and_hysteresis_above_uvlo():
    bench = _settled_bench(1000)
    bench["solver"]["max_step_s"] = 0.1e-6
    bench["step_s"] = 0.1e-6
    bench["sources"][0]["resistance_ohm"] = 0.001
    bench["sources"].append({
        "id": "hold", "net": "VOUT", "kind": "pwl", "value": 5,
        "points": [[0, 5], [50e-6, 5], [50.1e-6, 5.2], [85e-6, 5.2],
                   [85.1e-6, 5.07], [120e-6, 5.07], [120.1e-6, 5], [300e-6, 5]],
        "resistance_ohm": 0.001,
    })
    times, traces = _run_bench(_design({
        "reverse_trip_v": 0.1, "reverse_release_v": 0.04, "reverse_delay_s": 20e-6,
    }), bench)
    before = _window(times, 52e-6, 65e-6)
    blocked = _window(times, 75e-6, 84e-6)
    hysteresis = _window(times, 95e-6, 115e-6)
    released = _window(times, 140e-6, 160e-6)
    assert min(traces["vin"]) > 2.8
    assert all(traces["vout"][i] - traces["vin"][i] > 0.1 for i in before)
    assert all(round(traces["revblk"][i]) == 0 for i in before)
    assert all(round(traces["revblk"][i]) == 1 for i in blocked + hysteresis)
    assert all(0.04 < traces["vout"][i] - traces["vin"][i] < 0.1 for i in hysteresis)
    assert all(round(traces["revblk"][i]) == 0 for i in released)


@pytest.mark.skipif(not _HAS_NGSPICE, reason="ngspice unavailable")
@pytest.mark.parametrize(("rearm", "expected_state"), [(0.8, 2), (5.2, 0)])
def test_warm_and_cold_restart_delay(rearm, expected_state):
    bench = _settled_bench(1000)
    bench["sources"][1].update(kind="pwl", points=[
        [0, 3.3], [100e-6, 3.3], [101e-6, 0], [120e-6, 0], [121e-6, 3.3], [300e-6, 3.3],
    ])
    times, traces = _run_bench(_design({"rearm_v": rearm, "startup_delay_s": 100e-6}), bench)
    early = _window(times, 135e-6, 215e-6)
    assert all(round(traces["state"][i]) == expected_state for i in early)
    assert min(traces["vout"][i] for i in early) > 4.7
    assert round(traces["state"][-1]) == 2


@pytest.mark.skipif(not _HAS_NGSPICE, reason="ngspice unavailable")
def test_reverse_block_does_not_enable_discharge():
    bench = _settled_bench(1000)
    bench["sources"][0].update(kind="pwl", points=[
        [0, 5], [50e-6, 5], [51e-6, 4], [200e-6, 4], [201e-6, 5], [300e-6, 5],
    ])
    times, traces = _run_bench(_design({"off_discharge_ohm": 100}), bench)
    blocked = _window(times, 100e-6, 190e-6)
    assert all(round(traces["revblk"][i]) == 1 for i in blocked)
    assert min(traces["vout"][i] for i in blocked) > 4.0
    assert traces["vout"][blocked[0]] - traces["vout"][blocked[-1]] < 0.08
