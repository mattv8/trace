"""Checks for the TPS63802 averaged-model characterization."""

import math

import pytest

from tracecad.sim.devices.tps63802_data import (
    ASSUMPTIONS,
    BOUNDS,
    CHARACTERIZATION,
    DEFAULTS,
    FACTS,
    ORDERED,
    RATINGS,
    validate_v2,
)


def test_defaults_are_bounded_and_ordered():
    assert DEFAULTS.keys() == BOUNDS.keys()
    for name, value in DEFAULTS.items():
        low, high = BOUNDS[name]
        assert low <= value <= high
    for lower, upper in ORDERED:
        assert DEFAULTS[lower] < DEFAULTS[upper]


def test_sources_and_assumption_ranges():
    assert all(limit.source for limit in (FACTS | RATINGS).values())
    for assumption in ASSUMPTIONS.values():
        assert assumption.rationale
        assert assumption.low <= assumption.nominal <= assumption.high


def test_enable_and_mode_threshold_provenance():
    assert FACTS["enable_falling"][:3] == (0.97, 1.0, 1.03)
    assert FACTS["mode_high_min"][:3] == (1.2, None, None)
    assert FACTS["mode_low_max"][:3] == (None, None, 0.4)
    assert ASSUMPTIONS["mode_rising"].nominal == 1.2
    assert ASSUMPTIONS["mode_falling"].nominal == 0.4
    assert "enable_falling" not in ASSUMPTIONS


def test_switch_resistances_and_soft_start_are_datasheet_typicals():
    for name, value in {
        "buck_high_resistance": 0.047, "buck_low_resistance": 0.030,
        "boost_high_resistance": 0.043, "boost_low_resistance": 0.018,
        "soft_start": 224e-6,
    }.items():
        assert FACTS[name].typ == value
        assert FACTS[name].min is None and FACTS[name].max is None
        assert name not in ASSUMPTIONS


def test_valid_parameters():
    validate_v2({})
    validate_v2({"reference": 0.495, "boost_peak": 4.0, "buck_high_resistance": 0.075})


@pytest.mark.parametrize("parameters", [
    {"unknown": 1},
    {"reference": True},
    {"reference": "0.5"},
    {"reference": math.nan},
    {"reference": math.inf},
    {"reference": -math.inf},
    {"reference": 0.0},
    {"reference": 1.0},
])
def test_invalid_parameters(parameters):
    with pytest.raises(ValueError):
        validate_v2(parameters)


@pytest.mark.parametrize(("lower", "upper"), ORDERED)
@pytest.mark.parametrize("offset", [0.0, 0.01])
def test_ordered_thresholds_reject_equal_or_inverted(lower, upper, offset):
    with pytest.raises(ValueError, match=f"{lower} must be below {upper}"):
        validate_v2({lower: DEFAULTS[upper] + offset})


def test_characterization_contains_sourced_data_and_assumptions():
    assert CHARACTERIZATION["part"] == "TPS63802DLAR"
    assert CHARACTERIZATION["facts"] == {name: limit._asdict() for name, limit in (FACTS | RATINGS).items()}
    assert CHARACTERIZATION["assumptions"] == {
        name: assumption._asdict() for name, assumption in ASSUMPTIONS.items()
    }
