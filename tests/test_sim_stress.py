import math
import shutil

import pytest

from tracecad.sim.contracts import Binding
from tracecad.sim.service import _device_provenance


def test_shared_pads_preserve_single_pin_map():
    binding = Binding(model="resistor", pin_map={"a": "1"}, shared_pads={"a": ["2"]})
    assert binding.pin_map == {"a": "1"}
    assert binding.shared_pads == {"a": ["2"]}


def test_supply_paths_keep_tied_reverse_branch_order(monkeypatch):
    from tracecad.sim.compiler import supplies

    reverse_one = supplies._Way("D", "A", 1, True)
    reverse_two = supplies._Way("D", "A", 1, True)
    ways = [
        supplies._Way("A", "B", 1, False),
        supplies._Way("B", "D", 1, False),
        supplies._Way("A", "C", 1, False),
        supplies._Way("C", "D", 1, False),
        reverse_one,
        reverse_two,
    ]
    solved = supplies._solved
    snapshots = []
    minimum_calls = []

    def record_solve(net, driven, names, current_ways, ends):
        snapshots.append(current_ways)
        return solved(net, driven, names, current_ways, ends)

    def minimum(*args, **kwargs):
        minimum_calls.append(1)
        return min(*args, **kwargs)

    monkeypatch.setattr(supplies, "_solved", record_solve)
    monkeypatch.setattr(supplies, "min", minimum, raising=False)
    assert supplies._passed("A", 1, ways, {"D": 1}) == {"A", "B", "C", "D"}
    assert len(snapshots) == 3
    assert all(way is not reverse_one for way in snapshots[1])
    assert any(way is reverse_two for way in snapshots[1])
    assert len(minimum_calls) == 2


def test_shared_pads_and_control_pins_in_provenance():
    binding = {"pin_map": {"p": "1"}, "shared_pads": {"p": ["2"]}}
    model = {"kind": "resistor", "id": "resistor", "version": "1", "digest": "x",
             "mpn": None, "footprint": "R", "source": "", "verified": False, "limitations": [],
             "control_pins": {"p": {"pad": "1", "net": "V", "external_parts": [], "note": ""}}}
    result = _device_provenance({"simulation_spec": {"bindings": {"R1": binding}}},
                                {"models": {"R1": model}})
    assert result["R1"]["pins"] == {"p": "1"}
    assert result["R1"]["shared_pads"] == {"p": ["2"]}
    assert result["R1"]["control_pins"] == model["control_pins"]


def test_capacitor_contract_requires_a_limit():
    import pytest
    from pydantic import ValidationError

    from tracecad.sim.contracts import CapacitorStressLimit

    with pytest.raises(ValidationError):
        CapacitorStressLimit(kind="capacitor", mpn="C", terminals=("1", "2"), source="datasheet")


def _case(limit, *, negative="GND", extras=()):
    part = {"ref": "U1", "mpn": "PART", "footprint": "F", "value": "part", "pins": {"1": "POS", "2": negative}}
    spec = {"ground": "GND", "bindings": {"U1": {"model": limit["kind"]}}, "stress_limits": {"U1": limit}}
    for other in extras:
        spec["bindings"][other["ref"]] = {"model": "port"}
    design = {"components": [part, *extras], "simulation_spec": spec}
    bench = {"analysis": "tran", "probes": [{"id": "pos", "kind": "voltage", "net": "POS"}]}
    if negative != "GND":
        bench["probes"].append({"id": "neg", "kind": "voltage", "net": negative})
    return design, bench


def _run(limit, values, *, negative="GND", other_values=None, times=None, extras=(), corner=None):
    from tracecad.sim.stress import evaluate_stress, prepare_stress_targets

    design, bench = _case(limit, negative=negative, extras=extras)
    targets = prepare_stress_targets(design, bench, corner or {"id": "nominal"},
                                     {"U1": {"parameters": {"value": 0.68}}})
    wave = {"x": times or list(range(len(values))), "traces": [{"name": "pos", "values": values}]}
    if other_values is not None:
        wave["traces"].append({"name": "neg", "values": other_values})
    return evaluate_stress(targets, wave, bench)


def _capacitor(**limits):
    return {"kind": "capacitor", "mpn": "PART", "source": "datasheet", "terminals": ["1", "2"], **limits}


def _resistor(**limits):
    return {"kind": "resistor", "mpn": "PART", "source": "datasheet", "terminals": ["1", "2"],
            "footprint": "F", "resistance_ohm_range": [0.67, 0.69], **limits}


def test_capacitor_limits_and_floating_voltage():
    import pytest

    for rating, status in [(16, "exceeded"), (25, "within_limit")]:
        result = _run(_capacitor(max_peak_v=rating), [0, 16.818, 0])[0]
        assert result["status"] == status
        assert result["peak"] == pytest.approx(16.818, abs=0)
    result = _run(_capacitor(max_peak_v=10), [20, 25, 20], negative="NEG", other_values=[19, 18, 19])[0]
    assert result["peak"] == 7
    assert result["status"] == "within_limit"


def test_capacitor_reverse_and_peak_to_peak():
    results = _run(_capacitor(max_reverse_v=2, max_peak_to_peak_v=5), [0, -3, 4, 0])
    assert [(item["quantity"], item["peak"], item["status"]) for item in results] == [
        ("reverse_voltage", 3, "exceeded"), ("peak_to_peak_voltage", 7, "exceeded")]


def test_omitted_port_and_missing_data():
    from tracecad.sim.stress import evaluate_stress, prepare_stress_targets

    tvs = {"ref": "D1", "value": "TVS", "pins": {"1": "POS", "2": "GND"}}
    assert _run(_capacitor(max_peak_v=25), [0, 1], extras=[tvs])[0]["omitted_protection"] == [
        {"ref": "D1", "value": "TVS", "net": "POS"}]
    design, bench = _case(_capacitor(max_peak_v=16))
    design["components"][0]["mpn"] = "other"
    targets = prepare_stress_targets(design, bench, {"id": "nominal"}, {})
    assert "MPN" in evaluate_stress(targets, {}, bench)[0]["detail"]
    design["components"][0]["mpn"] = "PART"
    bench["probes"] = []
    targets = prepare_stress_targets(design, bench, {"id": "nominal"}, {})
    assert "POS" in evaluate_stress(targets, {}, bench)[0]["detail"]


def test_resistor_outside_curve_exposes_measurements():
    import pytest

    limit = _resistor(pulse_power_curve_w=[[10e-6, 100], [1e-3, 10]])
    times = [i * 0.1e-6 for i in range(31)]
    values = [0] * 5 + [12.592] * 20 + [0] * 6
    result = _run(limit, values, times=times)[0]
    assert result["status"] == "insufficient_data"
    assert "does not extrapolate" in result["detail"]
    assert result["peak"] == pytest.approx(12.592 ** 2 / .68, abs=0)
    assert result["unit"] == "W"
    assert result["peak_diff_v"] == pytest.approx(12.592, abs=0)
    assert result["peak_current_a"] == pytest.approx(12.592 / .68, rel=1e-12, abs=0)
    assert result["peak_power_w"] == pytest.approx(12.592 ** 2 / .68, abs=0)
    assert result["duration_s"] > 0 and result["energy_j"] > 0
    assert "pulse_duration_s" not in result


def test_resistor_requires_pulse_curve():
    result = _run(_resistor(continuous_power_w=1), [0, 1, 0])[0]
    assert result["status"] == "insufficient_data"
    assert "Continuous power" in result["detail"]


def test_resistor_curve_interpolation_and_resolution():
    import pytest

    limit = _resistor(pulse_power_curve_w=[[1e-6, 1000], [100e-6, 10]])
    times = [i * 1e-6 for i in range(31)]
    values = [0] * 5 + [6.8] * 10 + [0] * 16
    result = _run(limit, values, times=times)[0]
    assert result["status"] == "within_limit"
    expected = 1000 * (result["duration_s"] / 1e-6) ** -1
    assert result["margin"] == pytest.approx(expected - 68, rel=1e-12, abs=0)
    coarse = _run(limit, [0, 6.8, 0], times=[0, 1e-6, 2e-6])[0]
    assert coarse["status"] == "insufficient_data"
    assert "resolution" in coarse["detail"]


def test_resistor_repeated_pulses_are_not_single_pulse():
    limit = _resistor(pulse_power_curve_w=[[1e-6, 1000], [1e-3, 1]], max_pulses=1)
    values = [0] * 5 + [6.8] * 10 + [0] * 10 + [6.8] * 10 + [0] * 5
    result = _run(limit, values, times=[i * 1e-6 for i in range(len(values))])[0]
    assert result["pulse_count"] == 2
    assert result["status"] == "insufficient_data"
    assert "count" in result["detail"]


def test_contract_links_and_validation_accept_json_terminals():
    import pytest
    from pydantic import ValidationError

    from tracecad.sim.contracts import SimulationSpec

    data = {"version": 1, "ground": "GND", "bindings": {"U1": {"model": "capacitor"}},
            "stress_limits": {"U1": _capacitor(max_peak_v=16)}}
    assert SimulationSpec.model_validate(data).stress_limits["U1"].terminals == ("1", "2")
    data["bindings"]["U1"]["model"] = "resistor"
    with pytest.raises(ValidationError):
        SimulationSpec.model_validate(data)
    data["bindings"]["U1"]["model"] = "capacitor"
    data["stress_limits"]["U1"]["terminals"] = ["1", "1"]
    with pytest.raises(ValidationError):
        SimulationSpec.model_validate(data)


def test_split_pad_requires_attached_probe_and_reversed_differential():
    from tracecad.sim.stress import evaluate_stress, prepare_stress_targets

    design, bench = _case(_capacitor(max_peak_v=10), negative="NEG")
    design["simulation_spec"]["interconnect"] = [{"anchor": "root", "terminals": [
        {"ref": "U1", "pad": "1", "node": "leaf"}]}]
    target = prepare_stress_targets(design, bench, {"id": "c"}, {})[0]
    assert "U1.1" in target["detail"]
    bench["probes"] = [{"id": "reverse", "kind": "voltage", "net": "NEG", "return_net": "POS",
                         "return_at": {"ref": "U1", "pad": "1"}}]
    targets = prepare_stress_targets(design, bench, {"id": "c"}, {})
    wave = {"x": [0, 1], "traces": [{"name": "reverse", "values": [0, -7]}]}
    assert evaluate_stress(targets, wave, bench)[0]["peak"] == 7
    bench["solver"] = {"record_from_s": 0.1}
    assert "record_from_s" in evaluate_stress(targets, wave, bench)[0]["detail"]


def test_resistor_curve_contract_and_temperature_checks():
    import pytest
    from pydantic import ValidationError

    from tracecad.sim.contracts import ResistorStressLimit
    from tracecad.sim.stress import prepare_stress_targets

    limit = _resistor(pulse_energy_curve_j=[[1e-6, 1e-3], [1e-3, 1]], temperature_c_range=[-20, 25])
    ResistorStressLimit.model_validate(limit)
    design, bench = _case(limit)
    models = {"U1": {"parameters": {"value": .68}}}
    assert "temperature" in prepare_stress_targets(design, bench, {"id": "c"}, models)[0]["detail"]
    assert "detail" not in prepare_stress_targets(design, bench, {"id": "c", "temperature_c": 20}, models)[0]
    limit["pulse_energy_curve_j"] = [[1e-6, 1e-3], [1e-6, 1]]
    with pytest.raises(ValidationError):
        ResistorStressLimit.model_validate(limit)


def test_resistor_energy_curve_and_voltage_cap():
    import pytest

    times = [i * 1e-6 for i in range(31)]
    values = [0] * 5 + [6.8] * 10 + [0] * 16
    energy = _resistor(pulse_energy_curve_j=[[1e-6, 1e-3], [100e-6, 1e-1]])
    result = _run(energy, values, times=times)[0]
    assert result["quantity"] == "pulse_energy"
    assert result["allowed"] == pytest.approx(result["duration_s"] * 1000, rel=1e-12, abs=0)
    power = _resistor(pulse_power_curve_w=[[1e-6, 1000], [100e-6, 1000]], max_pulse_voltage_v=3.4)
    result = _run(power, values, times=times)[0]
    assert result["status"] == "exceeded"
    assert result["allowed"] == pytest.approx(3.4 ** 2 / .68, rel=1e-12, abs=0)


def test_rectangular_pulse_rejected_against_exponential_decay_envelope():
    times = [i * 1e-6 for i in range(31)]
    values = [0] * 5 + [6.8] * 10 + [0] * 16
    limit = _resistor(pulse_power_curve_w=[[1e-6, 1000], [100e-6, 10]], waveform="exponential_decay")
    result = _run(limit, values, times=times)[0]
    assert result["status"] == "insufficient_data"
    assert "exponential-decay" in result["detail"]


def test_exponential_decay_pulse_matches_its_envelope():
    times = [i * 1e-6 for i in range(81)]
    values = [0] + [6.8 * math.exp(-t / 10e-6) for t in times[1:]]
    limit = _resistor(pulse_power_curve_w=[[1e-6, 1000], [100e-6, 10]], waveform="exponential_decay")
    result = _run(limit, values, times=times)[0]
    assert result["status"] == "within_limit"
    assert result["pulse_count"] == 1


def test_pulse_energy_voltage_cap_is_independent_of_energy_curve():
    times = [i * 1e-6 for i in range(31)]
    values = [0] * 5 + [6.8] * 10 + [0] * 16
    limit = _resistor(pulse_energy_curve_j=[[1e-6, 1e-3], [100e-6, 1e-1]], max_pulse_voltage_v=3.4)
    result = _run(limit, values, times=times)[0]
    assert result["status"] == "exceeded"
    assert result["margin"] > 0
    assert "Peak voltage exceeds the 3.4 V maximum pulse voltage." in result["envelope_notes"]


def test_huge_pulse_voltage_limit_does_not_overflow():
    times = [i * 1e-6 for i in range(31)]
    values = [0] * 5 + [6.8] * 10 + [0] * 16
    limit = _resistor(pulse_power_curve_w=[[1e-6, 1000], [100e-6, 10]], max_pulse_voltage_v=1e200)
    result = _run(limit, values, times=times)[0]
    assert result["status"] == "within_limit"
    assert "Power is capped by the maximum pulse voltage." not in result["envelope_notes"]


@pytest.mark.parametrize("fault", ["open", "short"])
def test_faulted_resistor_is_skipped_while_intact_capacitor_is_evaluated(fault):
    from tracecad.sim.stress import evaluate_stress, prepare_stress_targets

    resistor = {"ref": "U1", "mpn": "PART", "footprint": "F", "value": "part", "pins": {"1": "POS", "2": "GND"}}
    capacitor = {"ref": "C1", "mpn": "CAP", "footprint": "C", "value": "cap", "pins": {"1": "POS", "2": "GND"}}
    spec = {"ground": "GND", "bindings": {"U1": {"model": "resistor"}, "C1": {"model": "capacitor"}},
            "stress_limits": {
                "U1": _resistor(pulse_power_curve_w=[[1e-6, 1000], [100e-6, 10]]),
                "C1": {**_capacitor(max_peak_v=10), "mpn": "CAP"}}}
    design = {"components": [resistor, capacitor], "simulation_spec": spec}
    bench = {"analysis": "tran", "probes": [{"id": "pos", "kind": "voltage", "net": "POS"}]}
    corner = {"id": f"{fault}_r", "faults": {"U1": fault}}
    models = {"U1": {"parameters": {"value": 0.68}}}
    targets = prepare_stress_targets(design, bench, corner, models)
    wave = {"x": [i * 1e-6 for i in range(31)], "traces": [{"name": "pos", "values": [0] * 5 + [6.8] * 10 + [0] * 16}]}
    results = {item["ref"]: item for item in evaluate_stress(targets, wave, bench)}
    assert results["U1"]["status"] == "insufficient_data"
    assert "faulted" in results["U1"]["detail"]
    assert results["C1"]["status"] == "within_limit"
    assert results["C1"]["peak"] == pytest.approx(6.8, abs=0)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("apart", [False, True])
def test_service_stress_advisories_preserve_wave_and_checks(tmp_path, monkeypatch, apart):
    from test_sim_allowance import Allowed, filter_design

    from tracecad.sim import metered, service

    design = filter_design()
    capacitor = next(part for part in design["components"] if part["ref"] == "C1")
    capacitor["pins"]["1"] = "IN"
    capacitor["mpn"] = "TEST-C"
    bench = design["simulation_spec"]["testbenches"][0]
    bench["sources"][0]["value"] = 16.818
    bench["assertions"][0] = {"id": "high", "requirement": "r", "probe": "p0", "metric": "max", "maximum": 20}
    if apart:
        monkeypatch.setattr(metered, "APART_NUMBERS", 0)
    plain = service.run(design, {})
    assert plain["status"] == "simulated", plain
    assert "stress_advisories" not in plain
    assert plain["checks"][0]["status"] == "pass"
    reports = []
    for rating in (16, 25):
        design["simulation_spec"]["stress_limits"] = {"C1": {
            "kind": "capacitor", "mpn": "TEST-C", "terminals": ["1", "2"],
            "source": "test datasheet", "max_peak_v": rating}}
        report = service.run(design, {})
        allowed = service.run(design, {}, Allowed(tmp_path))
        assert report["status"] == allowed["status"] == "simulated", (report, allowed)
        assert report["stress_advisories"] == allowed["stress_advisories"]
        assert report["waveform_sha256"] == allowed["waveform_sha256"] == plain["waveform_sha256"]
        assert report["checks"] == allowed["checks"] == plain["checks"]
        reports.append(report)
    assert [report["stress_advisories"][0]["status"] for report in reports] == ["exceeded", "within_limit"]
    assert reports[0]["stress_advisories"][0]["peak"] == pytest.approx(16.818, rel=1e-9, abs=0)
