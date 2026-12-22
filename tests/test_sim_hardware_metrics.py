import pytest

from tracecad.sim.bench import evaluate
from tracecad.sim.contracts import Assertion


def measure(metric, values, *, times=None, reference=None, **options):
    x = times or list(range(len(values)))
    traces = [{"name": "v", "unit": "A", "values": values}]
    if reference is not None:
        traces.append({"name": "ref", "unit": "V", "values": reference})
        options["reference"] = "ref"
    assertion = {"id": "a", "probe": "v", "metric": metric, "minimum": 0, **options}
    return evaluate({"assertions": [assertion]}, {"axis": "s", "x": x, "traces": traces}, [])[0]


def test_integral_and_peak_metrics():
    assert measure("i2t", [0, 2, 0])["value"] == pytest.approx(8 / 3)
    assert measure("peak_abs", [-4, 2])["value"] == 4
    assert measure("i2t", [0, 2])["unit"] == "A²s"


@pytest.mark.parametrize(("metric", "expected"), [
    ("duration_below", 2),
    ("longest_above", 1),
    ("longest_below", 1),
    ("pulse_count", 2),
])
def test_threshold_metrics_interpolate(metric, expected):
    result = measure(metric, [0, 2, 0, 2, 0], threshold=1)
    assert result["value"] == pytest.approx(expected)


def test_settling_time_tracks_last_band_entry():
    assert measure("settling_time", [0, 2, 0, 1, 1], threshold=0.5)["value"] == pytest.approx(2.5)


def test_below_while_enabled_intersects_interpolated_intervals():
    result = measure("below_while_enabled", [0, 2, 0], reference=[0, 0, 2],
                     threshold=1, reference_threshold=1)
    assert result["value"] == pytest.approx(0.5)


def test_directional_delay_uses_separate_thresholds():
    result = measure("delay", [2, 2, 0, 0], reference=[4, 0, 0, 0],
                     threshold=1, reference_threshold=2, direction="falling",
                     reference_direction="falling")
    assert result["value"] == pytest.approx(1)


def test_time_and_current_metrics_fail_closed():
    assert measure("i2t", [1])["status"] == "unknown"
    assert measure("below_while_enabled", [0, 1], threshold=0.5)["status"] == "unknown"
    wave = {"axis": "Hz", "x": [0, 1], "traces": [{"name": "v", "unit": "A", "values": [0, 1]}]}
    result = evaluate({"assertions": [{"id": "a", "probe": "v", "metric": "i2t", "minimum": 0}]}, wave, [])[0]
    assert result["status"] == "unknown"


def test_schema_serialized_directional_delay():
    assertion = Assertion(id="a", requirement="r", probe="v", reference="ref", metric="delay",
                          threshold=1, reference_threshold=2, direction="falling",
                          reference_direction="falling", maximum=1)
    wave = {"axis": "s", "x": [0, 1, 2], "traces": [
        {"name": "v", "values": [2, 2, 0]}, {"name": "ref", "values": [4, 0, 0]},
    ]}
    assert evaluate({"assertions": [assertion.model_dump()]}, wave, [])[0]["value"] == pytest.approx(1)


def test_threshold_metrics_handle_plateaus_and_window_edges():
    assert measure("duration_below", [1, 1, 0, 1], threshold=1)["value"] == pytest.approx(2)
    assert measure("longest_above", [0, 2, 2, 0], threshold=1, start=1, stop=2)["value"] == 1
    assert measure("settling_time", [1, 1], threshold=0)["value"] == 0
    assert measure("settling_time", [0, 1], threshold=-1)["status"] == "unknown"


def test_i2t_requires_current_units():
    wave = {"axis": "s", "x": [0, 1], "traces": [{"name": "v", "unit": "V", "values": [0, 1]}]}
    result = evaluate({"assertions": [{"id": "a", "probe": "v", "metric": "i2t", "minimum": 0}]}, wave, [])[0]
    assert result["status"] == "unknown"


def test_below_while_enabled_many_alternating_intervals():
    values = [i % 2 for i in range(4001)]
    result = measure("below_while_enabled", values, reference=values,
                     threshold=0.75, reference_threshold=0.25)
    assert result["value"] == pytest.approx(2000)
    assert result["unit"] == "s"


def test_below_while_enabled_handles_disjoint_and_containing_intervals():
    alternating = [i % 2 for i in range(11)]
    assert measure("below_while_enabled", alternating, reference=[1] * 11,
                   threshold=0.5, reference_threshold=0.5)["value"] == pytest.approx(5)
    assert measure("below_while_enabled", alternating, reference=alternating,
                   threshold=0.5, reference_threshold=0.5)["value"] == 0


@pytest.mark.parametrize("metric", [
    "i2t", "duration_below", "longest_above", "longest_below",
    "settling_time", "pulse_count", "below_while_enabled", "delay",
])
@pytest.mark.parametrize("analysis", ["op", "ac", "dc", "digital", "invalid"])
def test_analog_timing_metrics_reject_nontransient_analysis(metric, analysis):
    wave = {"axis": "s", "x": [0, 1, 2], "traces": [
        {"name": "v", "unit": "A", "values": [0, 1, 0]},
        {"name": "ref", "unit": "V", "values": [0, 1, 0]},
    ]}
    assertion = {"id": "a", "probe": "v", "metric": metric, "threshold": 0.5,
                 "reference": "ref", "reference_threshold": 0.5, "minimum": 0}
    assert evaluate({"analysis": analysis, "assertions": [assertion]}, wave, [])[0]["status"] == "unknown"


@pytest.mark.parametrize("metric", [
    "i2t", "duration_below", "longest_above", "longest_below",
    "settling_time", "pulse_count", "below_while_enabled", "delay",
])
def test_analog_timing_metrics_reject_digital_step_waveforms(metric):
    wave = {"engine": "digital", "axis": "s", "x": [0, 1, 2], "traces": [
        {"name": "v", "unit": "A", "values": [0, 1, 0]},
        {"name": "ref", "unit": "V", "values": [0, 1, 0]},
    ]}
    assertion = {"id": "a", "probe": "v", "metric": metric, "threshold": 0.5,
                 "reference": "ref", "reference_threshold": 0.5, "minimum": 0}
    assert evaluate({"analysis": "tran", "assertions": [assertion]}, wave, [])[0]["status"] == "unknown"


@pytest.mark.parametrize(("metric", "unit"), [
    ("i2t", "A²s"), ("peak_abs", "A"), ("duration_below", "s"),
    ("longest_above", "s"), ("longest_below", "s"), ("settling_time", "s"),
    ("pulse_count", ""), ("below_while_enabled", "s"),
])
def test_metric_result_units(metric, unit):
    result = measure(metric, [0, 1, 0], reference=[0, 1, 0],
                     threshold=0.5, reference_threshold=0.25)
    assert result["status"] == "pass"
    assert result["unit"] == unit


def test_explicit_transient_analysis_is_accepted():
    assertion = {"id": "a", "probe": "v", "metric": "duration_below", "threshold": 0.5, "minimum": 0}
    wave = {"axis": "s", "x": [0, 1], "traces": [{"name": "v", "unit": "V", "values": [0, 1]}]}
    assert evaluate({"analysis": "tran", "assertions": [assertion]}, wave, [])[0]["value"] == 0.5


@pytest.mark.parametrize(("values", "expected"), [
    ([0, 1, 0], 0),
    ([0, 1, 1, 0], 0),
    ([0, 1, 1, 2], 1),
    ([2, 1, 2], 1),
    ([2, 2, 0], 0),
    ([1, 2, 1, 2], 2),
])
def test_pulse_count_requires_strictly_above_threshold(values, expected):
    assert measure("pulse_count", values, threshold=1)["value"] == expected


@pytest.mark.parametrize(("metric", "values"), [
    ("longest_above", [2, 1, 2]),
    ("longest_below", [0, 1, 0]),
    ("longest_above", [2, 1, 1, 2]),
    ("longest_below", [0, 1, 1, 0]),
])
def test_strict_intervals_break_at_threshold(metric, values):
    assert measure(metric, values, threshold=1)["value"] == 1


def test_strict_pulses_and_intervals_respect_window_boundaries():
    values = [0, 2, 1, 2, 0]
    assert measure("pulse_count", values, threshold=1, start=1, stop=4)["value"] == 1
    assert measure("pulse_count", values, threshold=1, start=2, stop=3)["value"] == 1
    assert measure("longest_above", values, threshold=1, start=1, stop=3)["value"] == 1


def test_delay_retains_legacy_crossing_on_threshold_touch():
    result = measure("delay", [0, 0, 1, 0], reference=[0, 1, 0, 0], threshold=1)
    assert result["value"] == 1
