from dataclasses import replace

import pytest

from tracecad.sim.characterization.series import (
    Point,
    Series,
    independent_variants,
    resolve,
    solver_hysteresis,
)


def test_interpolation_and_independent_variants():
    series = Series("efficiency", "U2", "LMR36510A", "ratio", "estimate", "bench estimate",
                    "input_v", {"temperature_c": 25, "output_v": 5, "load_a": 0.2}, (
                        Point(10, 0.8, 0.02), Point(20, 0.9, 0.04)))
    design = {"components": [{"ref": "U2", "mpn": "LMR36510A"}]}
    conditions = {"input_v": 15, "temperature_c": 25, "output_v": 5, "load_a": 0.2}
    result = resolve(series, design, conditions)
    assert result.value == pytest.approx(0.85)
    assert result.uncertainty == pytest.approx(0.03)
    assert independent_variants({"efficiency": result}, {"efficiency": result.value}) == [
        ("efficiency-low", {"efficiency": pytest.approx(0.82)}),
        ("efficiency-high", {"efficiency": pytest.approx(0.88)}),
    ]
    with pytest.raises(ValueError):
        resolve(series, design, {**conditions, "input_v": 21})
    with pytest.raises(ValueError):
        resolve(series, design, {**conditions, "temperature_c": 26})
    with pytest.raises(ValueError):
        resolve(series, {"components": [{"ref": "U2", "mpn": "other"}]},
                conditions)
    for invalid in (replace(series, source=""), replace(series, unit="V"),
                    replace(series, points=(Point(10, 1, 0.1),)),
                    replace(series, points=(Point(10, 0.8, -1),))):
        with pytest.raises(ValueError):
            resolve(invalid, design, conditions)


def test_zero_hysteresis_workaround_is_explicit():
    value, warning = solver_hysteresis(0, 0.004)
    assert value == 0.004
    assert "0 V" in warning and "0.004 V" in warning
    assert solver_hysteresis(0.001, 0.004)[0] == 0.004
    assert solver_hysteresis(0.005, 0.004) == (0.005, None)
    with pytest.raises(ValueError):
        solver_hysteresis(0, 0)


@pytest.mark.parametrize(("parameter", "ref", "mpn", "unit", "fixed"), [
    ("capacitance_ratio", "C10", "GRM", "ratio", {"temperature_c": 25}),
    ("mux_hysteresis", "U3", "TPS2116", "V", {"temperature_c": 25}),
    ("gpio_r", "U1", "ESP32-MINI-1-N4", "ohm",
     {"current_a": 0.01, "temperature_c": 25, "drive_strength": 2}),
    ("feed_r", "U1", "ESP32-MINI-1-N4", "ohm", {}),
])
def test_supported_parameter_part_applicability(parameter, ref, mpn, unit, fixed):
    axis = {"capacitance_ratio": "bias_v", "mux_hysteresis": "supply_v",
            "gpio_r": "supply_v", "feed_r": "temperature_c"}[parameter]
    series = Series(parameter, ref, mpn, unit, "calculation", "documented calculation",
                    axis, fixed, (Point(1, 0.5, 0.1),),
                    quantity={"mux_hysteresis": "pr1_hysteresis", "gpio_r": "source_resistance"}.get(parameter))
    design = {"components": [{"ref": ref, "mpn": mpn}]}
    result = resolve(series, design, {**fixed, axis: 1})
    assert result.provenance == "calculation"
    assert result.ref == ref


@pytest.mark.parametrize(("parameter", "ref", "mpn", "unit", "fixed", "quantity"), [
    ("mux_hysteresis", "U3", "TPS2116", "V", {"temperature_c": 25}, "pr1_hysteresis"),
    ("gpio_r", "U1", "ESP32-MINI-1-N4", "ohm",
     {"current_a": 0.01, "temperature_c": 25, "drive_strength": 2}, "source_resistance"),
])
def test_quantity_must_identify_the_actual_physical_parameter(parameter, ref, mpn, unit, fixed, quantity):
    series = Series(parameter, ref, mpn, unit, "measurement", "test",
                    "supply_v", fixed, (Point(3.3, 1, 0.1),), quantity=quantity)
    design = {"components": [{"ref": ref, "mpn": mpn}]}
    conditions = {**fixed, "supply_v": 3.3}
    resolve(series, design, conditions)
    for ambiguous in (None, "", "other"):
        with pytest.raises(ValueError, match="quantity"):
            resolve(replace(series, quantity=ambiguous), design, conditions)


def test_uncertainty_endpoints_must_be_finite():
    series = Series("feed_r", "U1", "ESP32-MINI-1-N4", "ohm", "estimate", "test",
                    "temperature_c", {}, (Point(25, 1.4e308, 1e308),))
    with pytest.raises(ValueError):
        resolve(series, {"components": [{"ref": "U1", "mpn": "ESP32-MINI-1-N4"}]},
                {"temperature_c": 25})
