import pytest

from tracecad.sim.bench import evaluate


def test_delay_selects_shorter_later_pair():
    wave = {"axis": "s", "x": [0, 1, 2, 3, 4, 5], "traces": [
        {"name": "ref", "values": [0, 1, 0, 0, 1, 0]},
        {"name": "v", "values": [0, 0, 1, 0, 0, 2]},
    ]}
    assertion = {"id": "a", "probe": "v", "reference": "ref", "metric": "delay",
                 "threshold": 0.5, "maximum": 1}
    result = evaluate({"analysis": "tran", "assertions": [assertion]}, wave, [])[0]
    assert result["status"] == "pass"
    assert result["value"] == pytest.approx(0.75)


def test_delay_reports_effective_crossings_and_window():
    assertion = {"id": "a", "probe": "v", "reference": "ref", "metric": "delay",
                 "threshold": 0.0, "minimum": 0, "start": 0.25, "stop": 2.5}
    wave = {"axis": "s", "x": [0, 1, 2, 3], "traces": [
        {"name": "v", "unit": "V", "values": [-1, -1, 1, 1]},
        {"name": "ref", "unit": "A", "values": [-1, 1, 1, 1]},
    ]}
    result = evaluate({"analysis": "tran", "assertions": [assertion]}, wave, [])[0]
    assert result["value"] == pytest.approx(1, abs=0)
    assert result["reference"] == "ref"
    assert result["direction"] == result["reference_direction"] == "rising"
    assert result["threshold"] == result["reference_threshold"] == 0.0
    assert result["threshold_unit"] == "V"
    assert result["reference_threshold_unit"] == "A"
    assert result["reference_threshold_inherited"] is True
    assert result["window_s"] == [0.25, 2.5]


def test_delay_no_crossing_retains_explicit_settings():
    assertion = {"id": "a", "probe": "v", "reference": "ref", "metric": "delay",
                 "threshold": 1, "reference_threshold": 2, "direction": "falling",
                 "reference_direction": "falling", "maximum": 3}
    wave = {"axis": "s", "x": [0, 1], "traces": [
        {"name": "v", "unit": "V", "values": [0, 0]},
        {"name": "ref", "unit": "V", "values": [0, 0]},
    ]}
    result = evaluate({"analysis": "tran", "assertions": [assertion]}, wave, [])[0]
    assert result["status"] == "unknown"
    assert result["reference_threshold"] == 2.0
    assert result["reference_threshold_inherited"] is False
    assert result["direction"] == result["reference_direction"] == "falling"
    assert result["window_s"] == [0.0, 1.0]


def test_falling_delay_with_explicit_zero_reference_threshold():
    assertion = {"id": "a", "probe": "v", "reference": "ref", "metric": "delay",
                 "threshold": 1, "reference_threshold": 0, "direction": "falling",
                 "reference_direction": "falling", "minimum": 0, "maximum": 2, "start": 0.25, "stop": 2.5}
    wave = {"axis": "s", "x": [0, 1, 2, 3], "traces": [
        {"name": "v", "unit": "V", "values": [2, 2, 0, 0]},
        {"name": "ref", "unit": "V", "values": [1, -1, -1, -1]},
    ]}
    result = evaluate({"analysis": "tran", "assertions": [assertion]}, wave, [])[0]
    assert result["status"] == "pass"
    assert result["value"] == pytest.approx(1)
    assert result["reference_threshold"] == 0
    assert result["reference_threshold_inherited"] is False
    assert result["window_s"] == [0.25, 2.5]
