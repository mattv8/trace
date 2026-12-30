import math
import shutil

import pytest

from tracecad.sim import devices, models, service
from tracecad.sim.devices.efuse import (
    OMITTED_BEHAVIOR_NOTE,
    EfuseFlt,
    EfuseQod,
    body_diode_current_a,
    inspect_efuse_controls,
)

_HAS_NGSPICE = shutil.which("ngspice") is not None
_EXPECTED_STATE_CODES = {
    0: "off", 1: "slewing", 2: "on", 3: "limiting",
    5: "fault_latched", 6: "retry_wait",
}


def _efuse_ref(alt_order: bool) -> str:
    """A1 sorts ahead of the passives, so the solver emits the eFuse first instead of last."""
    return "A1" if alt_order else "U1"


def _solver(method: str) -> dict:
    solver = {"method": method, "max_step_s": 2e-6}
    if method == "gear":
        solver["reltol"] = 1e-4
    return solver


def _qod_design(params: dict | None = None, *, alt_order: bool = False) -> dict:
    ref = _efuse_ref(alt_order)
    components = [
        {"ref": ref, "value": "TPS259535DSGR", "mpn": "TPS259535DSGR",
         "footprint": "Package_SON:WSON-8-1EP_2x2mm_P0.5mm_EP0.9x1.6mm",
         "pins": {
             "1": "DVDT", "2": "EN", "3": "VIN", "4": "VIN", "5": "VOUT",
             "6": "VOUT", "7": "ILIM", "8": "GND", "9": "GND",
         }},
        {"ref": "C_IN", "value": "1uF", "footprint": "Capacitor_SMD:C_0603",
         "pins": {"1": "VIN", "2": "GND"}},
        {"ref": "C_OUT", "value": "10uF", "footprint": "Capacitor_SMD:C_0805",
         "pins": {"1": "VOUT", "2": "GND"}},
        {"ref": "C_DVDT", "value": "1nF", "footprint": "Capacitor_SMD:C_0402",
         "pins": {"1": "DVDT", "2": "GND"}},
        {"ref": "R_ILIM", "value": "1k", "footprint": "Resistor_SMD:R_0402",
         "pins": {"1": "ILIM", "2": "GND"}},
    ]
    bindings = {
        ref: {
            "model": "efuse_qod",
            "pin_map": {
                "in": "3", "out": "5", "en": "2",
                "dvdt": "1", "ilim": "7", "qod": "6", "gnd": "8",
            },
            "shared_pads": {"in": ["4"], "gnd": ["9"]},
            "parameters": {**EfuseQod.DEFAULTS, **(params or {})},
        },
        "C_IN": {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}},
        "C_OUT": {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}},
        "C_DVDT": {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}},
        "R_ILIM": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
    }
    return {
        "components": components,
        "simulation_spec": {
            "version": 1, "ground": "GND", "bindings": bindings,
            "requirements": {}, "testbenches": [],
        },
    }


def _flt_design(params: dict | None = None, *, alt_order: bool = False) -> dict:
    ref = _efuse_ref(alt_order)
    components = [
        {"ref": ref, "value": "EFUSE", "mpn": "TPS259511DSGR",
         "footprint": "Package_SON:WSON-8-1EP_2x2mm_P0.5mm_EP0.9x1.6mm",
         "pins": {
             "1": "DVDT", "2": "EN", "3": "VIN", "4": "VIN", "5": "VOUT",
             "6": "FLT", "7": "ILIM", "8": "GND", "9": "GND",
         }},
        {"ref": "C_IN", "value": "1uF", "footprint": "Capacitor_SMD:C_0603",
         "pins": {"1": "VIN", "2": "GND"}},
        {"ref": "C_OUT", "value": "10uF", "footprint": "Capacitor_SMD:C_0805",
         "pins": {"1": "VOUT", "2": "GND"}},
        {"ref": "R_FLT", "value": "10k", "footprint": "Resistor_SMD:R_0402",
         "pins": {"1": "FLT", "2": "VPULL"}},
    ]
    bindings = {
        ref: {
            "model": "efuse_flt",
            "pin_map": {
                "in": "3", "out": "5", "en": "2",
                "dvdt": "1", "ilim": "7", "flt": "6", "gnd": "8",
            },
            "shared_pads": {"in": ["4"], "gnd": ["9"]},
            "parameters": {**EfuseFlt.DEFAULTS, **(params or {})},
        },
        "C_IN": {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}},
        "C_OUT": {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}},
        "R_FLT": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
    }
    return {
        "components": components,
        "simulation_spec": {
            "version": 1, "ground": "GND", "bindings": bindings,
            "requirements": {}, "testbenches": [],
        },
    }


def _run_bench(design: dict, bench: dict) -> tuple[list[float], dict[str, list[float]]]:
    spec = {**design["simulation_spec"], "testbenches": [bench]}
    result = service.run({**design, "simulation_spec": spec}, {"bench": bench["id"], "corner": "nominal"})
    assert result["status"] == "simulated", f"simulation failed: {result.get('limitations')}"
    traces = {trace["name"]: trace["values"] for trace in result["traces"]}
    return result["x"], traces


def _efuse_probes(ref: str, *, include_flt: bool = False) -> list[dict]:
    probes = [
        {"id": "vin", "kind": "voltage", "net": "VIN"},
        {"id": "vout", "kind": "voltage", "net": "VOUT"},
        {"id": "ipath", "kind": "device_current", "ref": ref, "observable": "path"},
        {"id": "state", "kind": "device_state", "ref": ref, "observable": "state"},
        {"id": "limiting", "kind": "device_state", "ref": ref, "observable": "limiting"},
        {"id": "latched", "kind": "device_state", "ref": ref, "observable": "fault_latched"},
    ]
    if include_flt:
        probes.append({"id": "flt", "kind": "voltage", "net": "FLT"})
    return probes


def test_inspect_efuse_controls_finds_external_components():
    component = {"ref": "U1", "pins": {"1": "SLEW", "7": "LIMIT"}}
    design = {"components": [
        component,
        {"ref": "C_dvdt", "pins": {"1": "SLEW", "2": "GND"}},
        {"ref": "R_ilim", "pins": {"1": "LIMIT", "2": "GND"}},
    ]}
    binding = {"pin_map": {"dvdt": "1", "ilim": "7"}}
    controls = inspect_efuse_controls(design, "U1", component, binding, {"kind": "efuse_qod"})
    assert controls["dvdt"]["external_parts"] == ["C_dvdt"]
    assert controls["ilim"]["external_parts"] == ["R_ilim"]
    assert "output_slew_v_per_s" in controls["dvdt"]["note"]
    assert "forward_limit_a" in controls["ilim"]["note"]


def test_inspect_efuse_controls_ignores_other_models():
    assert inspect_efuse_controls({}, "U1", {}, {}, {"kind": "protected_path"}) == {}


def test_inspection_sorts_references_and_ignores_unconnected_nets():
    component = {"ref": "U1", "pins": {"1": "SLEW", "7": ""}}
    design = {"components": [
        component,
        {"ref": "R2", "pins": {"1": "SLEW"}},
        {"ref": "R1", "pins": {"1": "SLEW"}},
        {"ref": "R3", "pins": {"1": ""}},
    ]}
    binding = {"pin_map": {"dvdt": "1", "ilim": "7"}}
    controls = inspect_efuse_controls(design, "U1", component, binding, {"kind": "efuse_flt"})
    assert controls["dvdt"]["external_parts"] == ["R1", "R2"]
    assert controls["ilim"]["external_parts"] == []
    assert controls["ilim"]["pad"] == "7"


@pytest.mark.parametrize(("name", "aux"), [("efuse_qod", "qod"), ("efuse_flt", "flt")])
def test_efuse_manifests_have_no_reverse_block_and_stay_exploratory(name, aux):
    assert name in devices.DEVICES
    desc = models.inspect(name)
    assert desc["terminals"] == ["in", "out", "en", "dvdt", "ilim", aux, "gnd"]
    assert desc["currents"] == ["path"]
    assert desc["state_codes"] == _EXPECTED_STATE_CODES
    assert "reverse_blocked" not in desc["states"]
    assert desc["verified"] is False
    assert desc["qualification_eligible"] is False
    assert OMITTED_BEHAVIOR_NOTE in desc["limitations"]
    expected_feeds = ((("in",), "out"), (("gnd",), "qod")) if name == "efuse_qod" else ((("in",), "out"),)
    assert devices.start_facts(name).feeds == expected_feeds


@pytest.mark.parametrize(("cls", "param", "value"), [
    (EfuseQod, "body_diode_v", 0.2),
    (EfuseQod, "body_diode_v", 2.0),
    (EfuseQod, "body_diode_v", math.nan),
    (EfuseQod, "qod_ohm", 0.5),
    (EfuseQod, "qod_ohm", 2e6),
    (EfuseQod, "recovery", 0.5),
    (EfuseFlt, "body_diode_v", 0.1),
    (EfuseFlt, "en_hysteresis", 1.2),
    (EfuseFlt, "uvlo_hysteresis", 2.8),
])
def test_efuse_rejects_invalid_parameters(cls, param, value):
    with pytest.raises(ValueError):
        cls.validate({**cls.DEFAULTS, param: value})


@pytest.mark.skipif(not _HAS_NGSPICE, reason="ngspice unavailable")
@pytest.mark.parametrize(("method", "alt_order"), [("trap", False), ("gear", True)])
def test_tps259535dsgr_powered_replug_and_qod_discharge(method, alt_order):
    design = _qod_design({
        "startup_delay_s": 50e-6,
        "output_slew_v_per_s": 20_000.0,
        "qod_ohm": 100.0,
    }, alt_order=alt_order)
    bench = {
        "id": "replug",
        "analysis": "tran",
        "duration_s": 1.2e-3,
        "step_s": 5e-6,
        "solver": _solver(method),
        "initial_v": {"VIN": 0.0, "VOUT": 0.0},
        "sources": [
            {
                "id": "vsrc", "net": "VIN", "kind": "dc", "value": 5.0, "resistance_ohm": 0.05,
                "contact": {"closed_s": [[20e-6, 1.2e-3]], "closed_ohm": 1e-3, "open_ohm": 1e9, "transition_s": 1e-6},
            },
            {
                "id": "ven", "net": "EN", "kind": "pwl", "value": 3.3,
                "points": [[0.0, 3.3], [700e-6, 3.3], [705e-6, 0.0], [1.2e-3, 0.0]],
            },
        ],
        "loads": [{"id": "rload", "net": "VOUT", "resistance_ohm": 100_000.0}],
        "probes": _efuse_probes(_efuse_ref(alt_order)),
    }
    times, traces = _run_bench(design, bench)
    on_window = [i for i, t in enumerate(times) if 550e-6 <= t <= 690e-6]
    assert on_window
    assert all(traces["vout"][i] > 4.7 for i in on_window)
    assert all(round(traces["state"][i]) == 2 for i in on_window)
    assert traces["vout"][-1] < 4.0


@pytest.mark.skipif(not _HAS_NGSPICE, reason="ngspice unavailable")
def test_body_diode_current_is_c1_at_both_joins():
    vf, ron, step = 0.65, 0.1, 1e-7
    upper_join = vf + 20 * 0.04

    def current(rev_v):
        return body_diode_current_a(rev_v, vf, ron)

    assert current(-1.0) == 0.0
    assert current(1.0) == pytest.approx((1.0 - vf) / ron, rel=1e-4)
    for join in (0.0, upper_join):
        left_slope = (current(join) - current(join - step)) / step
        right_slope = (current(join + step) - current(join)) / step
        assert right_slope == pytest.approx(left_slope, abs=1e-6)


@pytest.mark.skipif(not _HAS_NGSPICE, reason="ngspice unavailable")
@pytest.mark.parametrize(("method", "alt_order"), [("trap", False), ("gear", True)])
def test_disabled_efuse_backfeeds_vin_through_body_diode(method, alt_order):
    design = _qod_design({"body_diode_v": 0.65, "qod_ohm": 0.0}, alt_order=alt_order)
    bench = {
        "id": "backfeed",
        "analysis": "tran",
        "duration_s": 200e-6,
        "step_s": 2e-6,
        "solver": _solver(method),
        "initial_v": {"VIN": 0.0, "VOUT": 4.0},
        "sources": [
            {"id": "vhold", "net": "VOUT", "kind": "dc", "value": 4.0, "resistance_ohm": 0.2},
            {"id": "ven", "net": "EN", "kind": "dc", "value": 0.0},
        ],
        "loads": [{"id": "rin", "net": "VIN", "resistance_ohm": 100.0}],
        "probes": _efuse_probes(_efuse_ref(alt_order)),
    }
    _, traces = _run_bench(design, bench)
    assert traces["vin"][-1] > 3.0
    assert traces["ipath"][-1] < -0.02
    assert traces["vout"][-1] - traces["vin"][-1] == pytest.approx(0.65, abs=0.15)
    assert round(traces["state"][-1]) == 0


@pytest.mark.skipif(not _HAS_NGSPICE, reason="ngspice unavailable")
@pytest.mark.parametrize(("method", "alt_order"), [("trap", False), ("gear", True)])
def test_reverse_body_diode_past_the_upper_join_matches_the_model(method, alt_order):
    """VOUT held 2.0 V above a stiff VIN drives the diode beyond its linear-tail join at 1.45 V."""
    design = _qod_design({"qod_ohm": 0.0}, alt_order=alt_order)
    vf = EfuseQod.DEFAULTS["body_diode_v"]
    ron = EfuseQod.DEFAULTS["on_resistance"]
    bench = {
        "id": "upper_join",
        "analysis": "tran",
        "duration_s": 100e-6,
        "step_s": 2e-6,
        "solver": _solver(method),
        "initial_v": {"VIN": 0.0, "VOUT": 2.0},
        "sources": [
            {"id": "vhold", "net": "VOUT", "kind": "dc", "value": 2.0, "resistance_ohm": 0.01},
            {"id": "vin_gnd", "net": "VIN", "kind": "dc", "value": 0.0, "resistance_ohm": 0.001},
            {"id": "ven", "net": "EN", "kind": "dc", "value": 0.0},
        ],
        "probes": _efuse_probes(_efuse_ref(alt_order)),
    }
    _, traces = _run_bench(design, bench)
    rev_v = traces["vout"][-1] - traces["vin"][-1]
    assert rev_v > vf + 20 * 0.04
    assert -traces["ipath"][-1] == pytest.approx(body_diode_current_a(rev_v, vf, ron), rel=0.05)


@pytest.mark.skipif(not _HAS_NGSPICE, reason="ngspice unavailable")
@pytest.mark.parametrize(("method", "alt_order"), [("trap", False), ("gear", True)])
def test_efuse_flt_overload_latches_and_pulls_flt_low(method, alt_order):
    design = _flt_design({
        "startup_delay_s": 20e-6,
        "output_slew_v_per_s": 100_000.0,
        "forward_limit_a": 1.0,
        "limit_response_s": 10e-6,
        "fault_blanking_s": 100e-6,
        "recovery": 0.0,
    }, alt_order=alt_order)
    bench = {
        "id": "flt_latch",
        "analysis": "tran",
        "duration_s": 400e-6,
        "step_s": 2e-6,
        "solver": _solver(method),
        "initial_v": {"VIN": 5.0, "VOUT": 0.0},
        "sources": [
            {"id": "vsrc", "net": "VIN", "kind": "dc", "value": 5.0, "resistance_ohm": 0.05},
            {"id": "ven", "net": "EN", "kind": "dc", "value": 3.3},
            {"id": "vpull", "net": "VPULL", "kind": "dc", "value": 3.3},
        ],
        "loads": [{"id": "rload", "net": "VOUT", "resistance_ohm": 4.0}],
        "probes": _efuse_probes(_efuse_ref(alt_order), include_flt=True),
    }
    times, traces = _run_bench(design, bench)
    limiting_window = [i for i, t in enumerate(times) if 60e-6 <= t <= 120e-6]
    assert limiting_window
    assert any(round(traces["limiting"][i]) == 1 and traces["flt"][i] < 0.5 for i in limiting_window)
    assert round(traces["latched"][-1]) == 1
    assert round(traces["state"][-1]) == 5
    assert traces["flt"][-1] < 0.5


def test_efuse_inspect_and_run_report_controls_and_omitted_behavior():
    design = _qod_design()
    info = service.inspect_design(design)
    u1_model = next(part for part in info["models"] if part["ref"] == "U1")
    assert u1_model["control_pins"]["dvdt"]["external_parts"] == ["C_DVDT"]
    assert u1_model["control_pins"]["ilim"]["external_parts"] == ["R_ILIM"]
    assert any(
        item["code"] == "OMITTED_BEHAVIOR" and item["ref"] == "U1" and OMITTED_BEHAVIOR_NOTE in item["message"]
        for item in info["diagnostics"]
    )

    if not _HAS_NGSPICE:
        return
    bench = {
        "id": "prov",
        "analysis": "op",
        "sources": [
            {"id": "vsrc", "net": "VIN", "kind": "dc", "value": 5.0},
            {"id": "ven", "net": "EN", "kind": "dc", "value": 3.3},
        ],
        "loads": [{"id": "rload", "net": "VOUT", "resistance_ohm": 100.0}],
        "probes": [{"id": "vout", "kind": "voltage", "net": "VOUT"}],
    }
    report = service.run({**design, "simulation_spec": {**design["simulation_spec"], "testbenches": [bench]}},
                         {"bench": "prov", "corner": "nominal"})
    assert report["status"] == "simulated"
    prov = report["device_provenance"]["U1"]
    assert prov["shared_pads"] == {"in": ["4"], "gnd": ["9"]}
    assert prov["control_pins"]["dvdt"]["external_parts"] == ["C_DVDT"]
    assert prov["control_pins"]["ilim"]["external_parts"] == ["R_ILIM"]
