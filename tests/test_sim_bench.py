import pytest

from tracecad.sim.bench import _window, evaluate
from tracecad.sim.contracts import SimulationSpec


@pytest.mark.parametrize(("start", "stop", "digital", "expected"), [
    (1, 3, False, ([1, 2, 3], [1, 0, 1])),
    (0.25, 2.5, False, ([0.25, 1, 2, 2.5], [0.25, 1, 0, 0.5])),
    (0.25, 2.5, True, ([0.25, 1, 2, 2.5], [0, 1, 0, 0])),
    (1, 1, True, ([1], [1])),
    (2.5, 3.000000001, False, ([2.5, 3], [0.5, 1])),
])
def test_assertion_window_samples_each_endpoint_once(start, stop, digital, expected):
    edges = {"start": start, "stop": stop}
    assert _window([0, 1, 2, 3], [0, 1, 0, 1], edges, digital=digital) == expected


def test_schema_rejects_nonfinite_and_dangling_probe():
    with pytest.raises(ValueError):
        SimulationSpec.model_validate({"version": 1, "ground": "GND", "testbenches": [
            {"id": "b", "analysis": "op", "sources": [{"id": "s", "net": "n", "kind": "dc", "value": float("nan")}]}
        ]})
    with pytest.raises(ValueError):
        SimulationSpec.model_validate({"version": 1, "ground": "GND", "testbenches": [
            {"id": "b", "analysis": "op", "assertions": [{"id": "a", "requirement": "r", "probe": "missing", "metric": "last"}]}
        ]})


def test_measurement_and_unsupported_effect():
    bench = {"assertions": [{"id": "a", "requirement": "r", "probe": "v", "metric": "max", "maximum": 3},
                            {"id": "b", "requirement": "r", "probe": "v", "metric": "last", "effect": "thermal"}]}
    wave = {"x": [0, 1, 2], "traces": [{"name": "v", "values": [0, 2, 1]}]}
    checks = evaluate(bench, wave, [])
    assert checks[0]["status"] == "pass"
    assert checks[0]["value"] == 2
    assert checks[1]["status"] == "unknown"


def test_timing_measurements_interpolate_crossings():
    wave = {"axis": "s", "x": [0, 1, 2, 3, 4], "traces": [{"name": "v", "values": [0, 1, 0, 1, 0]}]}
    assertions = [
        {"id": "freq", "probe": "v", "metric": "frequency", "threshold": 0.5, "minimum": 0.5},
        {"id": "above", "probe": "v", "metric": "duration_above", "threshold": 0.5, "minimum": 2},
    ]
    checks = evaluate({"assertions": assertions}, wave, [])
    assert checks[0]["value"] == pytest.approx(0.5)
    assert checks[1]["value"] == pytest.approx(2)


def test_window_reaches_the_declared_end_although_the_last_sample_is_a_rounding_error_earlier():
    wave = {"axis": "s", "x": [0, 0.25, 0.4999999999999999], "traces": [{"name": "v", "values": [0, 1, 3]}]}
    window = {"id": "a", "probe": "v", "metric": "max", "start": 0.25, "maximum": 4}
    (whole,) = evaluate({"assertions": [{**window, "stop": 0.5}]}, wave, [])
    assert (whole["status"], whole["value"]) == ("pass", 3)
    (beyond,) = evaluate({"assertions": [{**window, "stop": 0.500001}]}, wave, [])
    assert beyond["status"] == "unknown"


def test_unbounded_assertion_is_not_a_pass():
    wave = {"x": [0], "traces": [{"name": "v", "values": [1]}]}
    checks = evaluate({"assertions": [{"id": "a", "probe": "v", "metric": "last"}]}, wave, [])
    assert checks[0]["status"] == "unknown"


def test_transient_mean_and_rms_are_time_weighted():
    wave = {"axis": "s", "x": [0, 1, 4], "traces": [{"name": "v", "unit": "V", "values": [0, 2, 2]}]}
    assertions = [{"id": metric, "requirement": "r", "probe": "v", "metric": metric, "minimum": 0}
                  for metric in ("mean", "rms")]
    checks = evaluate({"assertions": assertions}, wave, [])
    assert checks[0]["value"] == pytest.approx(1.75)
    assert checks[1]["value"] == pytest.approx((10 / 3) ** 0.5)
    assert checks[0]["requirement"] == "r"
    assert checks[0]["probe"] == "v"
    assert checks[0]["metric"] == "mean"
    assert checks[0]["unit"] == "V"
    assert checks[0]["minimum"] == 0


def test_time_metrics_and_energy_require_correct_axis_and_units():
    assertions = [{"id": "d", "probe": "v", "metric": "duration_above", "threshold": 0.5, "minimum": 0},
                  {"id": "e", "probe": "v", "metric": "energy", "minimum": 0}]
    wave = {"axis": "Hz", "x": [0, 1], "traces": [{"name": "v", "unit": "V", "values": [0, 1]}]}
    assert all(c["status"] == "unknown" for c in evaluate({"assertions": assertions}, wave, []))
    wave["axis"] = "s"
    assert evaluate({"assertions": assertions}, wave, [])[1]["status"] == "unknown"


def test_nonfinite_margin_is_unknown():
    wave = {"x": [0], "traces": [{"name": "v", "unit": "V", "values": [1e308]}]}
    checks = evaluate({"assertions": [{"id": "a", "probe": "v", "metric": "last", "minimum": -1e308}]}, wave, [])
    assert checks[0]["status"] == "unknown"
    assert "margin" not in checks[0]


def test_digital_duration_and_nested_schema_are_required():
    base = {"version": 1, "ground": "GND", "testbenches": [{"id": "b", "analysis": "digital"}]}
    with pytest.raises(ValueError):
        SimulationSpec.model_validate(base)
    base["testbenches"][0].update(duration_s=1, digital={"events": [{"net": "n", "time_s": float("nan"), "level": "1"}]})
    with pytest.raises(ValueError):
        SimulationSpec.model_validate(base)


def test_delay_uses_nearest_later_rising_crossing():
    wave = {"axis": "s", "x": [0, 1, 2, 3, 4, 5],
            "traces": [{"name": "ref", "values": [0, 1, 0, 0, 1, 0]},
                       {"name": "v", "values": [0, 0, 1, 0, 0, 2]}]}
    assertion = {"id": "d", "probe": "v", "reference": "ref", "metric": "delay",
                 "threshold": 0.5, "maximum": 1}
    check = evaluate({"assertions": [assertion]}, wave, [])[0]
    assert check["value"] == pytest.approx(0.75)
    assert check["unit"] == "s"
    assert check["status"] == "pass"


def test_digital_window_uses_right_continuous_values_after_reset():
    wave = {"engine": "digital", "axis": "s", "x": [0, 2, 4, 6],
            "traces": [{"name": "q", "unit": "", "values": [-1, 0, 1, 1]}]}
    assertions = [
        {"id": "at", "probe": "q", "metric": "at", "start": 2, "stop": 6, "at": 3, "maximum": 0},
        {"id": "boundary", "probe": "q", "metric": "at", "start": 2, "stop": 6, "at": 4, "minimum": 1},
        {"id": "end", "probe": "q", "metric": "last", "start": 2, "stop": 3, "maximum": 0},
        {"id": "max", "probe": "q", "metric": "max", "start": 2, "stop": 6, "minimum": 1},
        {"id": "min", "probe": "q", "metric": "min", "start": 2, "stop": 6, "maximum": 0},
    ]
    checks = evaluate({"assertions": assertions}, wave, [])
    assert [check["value"] for check in checks] == [0, 1, 0, 1, 0]
    assert all(check["status"] == "pass" for check in checks)


def test_digital_unknown_window_reference_and_unsupported_metrics():
    wave = {"engine": "digital", "axis": "s", "x": [0, 2, 4, 6],
            "traces": [{"name": "q", "unit": "", "values": [0, 1, 1, 1]},
                       {"name": "ref", "unit": "", "values": [-1, 0, -2, 0]}]}
    assertions = [
        {"id": "window", "probe": "ref", "metric": "last", "start": 2, "stop": 6, "minimum": 0},
        {"id": "reference", "probe": "q", "reference": "ref", "metric": "max",
         "start": 2, "stop": 6, "minimum": 0},
        {"id": "mean", "probe": "q", "metric": "mean", "minimum": 0},
        {"id": "after", "probe": "ref", "metric": "last", "start": 6, "stop": 6, "minimum": 0},
    ]
    checks = evaluate({"assertions": assertions}, wave, [])
    assert [check["status"] for check in checks] == ["unknown", "unknown", "unknown", "pass"]
    assert all("margin" not in check for check in checks[:3])


def test_ac_gain_interpolates_magnitudes_at_requested_frequency():
    wave = {"axis": "Hz", "x": [10, 20, 30],
            "traces": [{"name": "out", "unit": "V", "values": [1, 3, 5]},
                       {"name": "ref", "unit": "V", "values": [1, 1, 1]}]}
    assertion = {"id": "gain", "probe": "out", "reference": "ref", "metric": "gain",
                 "at": 15, "minimum": 2, "maximum": 2}
    check = evaluate({"analysis": "ac", "assertions": [assertion]}, wave, [])[0]
    assert check["value"] == pytest.approx(2)
    assert check["status"] == "pass"
    assertion.pop("at")
    assert evaluate({"analysis": "ac", "assertions": [assertion]}, wave, [])[0]["status"] == "unknown"
    assertion["at"] = 15
    wave["traces"][1]["values"] = [0, 0, 0]
    check = evaluate({"analysis": "ac", "assertions": [assertion]}, wave, [])[0]
    assert check["status"] == "unknown"
    assert "margin" not in check


def test_contract_rejects_invalid_ac_sweep_sine_temperature_and_bool_version():
    def spec(bench, **extra):
        return {"version": 1, "ground": "GND", "testbenches": [bench], **extra}

    sweep = {"start": 1, "stop": 10, "points": 2}
    with pytest.raises(ValueError):
        SimulationSpec.model_validate(spec({"id": "b", "analysis": "ac", "sweep": sweep}))
    source = {"id": "s", "net": "N", "kind": "dc", "value": 1}
    dc = {"id": "b", "analysis": "dc", "sources": [source], "sweep": {**sweep, "source": "s"}}
    SimulationSpec.model_validate(spec(dc))
    with pytest.raises(ValueError):
        SimulationSpec.model_validate(spec({"id": "b", "analysis": "op", "sources": [
            {"id": "s", "net": "N", "kind": "sine", "value": 0, "frequency_hz": 1}]}))
    for temperature in (-273.15, 1000.01):
        with pytest.raises(ValueError):
            SimulationSpec.model_validate(spec({"id": "b", "analysis": "op",
                                                "corners": [{"id": "c", "temperature_c": temperature}]}))
    SimulationSpec.model_validate(spec({"id": "b", "analysis": "op",
                                        "corners": [{"id": "c", "temperature_c": 1000}]}))
    with pytest.raises(ValueError):
        SimulationSpec.model_validate({"version": True, "ground": "GND"})
