import pytest

from tracecad.sim import models


def resolve_value(kind, value):
    component = {"value": value, "pins": {"1": "A", "2": "B"}}
    return models.resolve(component, {"model": kind, "pin_map": {"p": "1", "n": "2"}})


@pytest.mark.parametrize(("kind", "value", "expected"), [
    ("capacitor", "4.7uF 100V", 4.7e-6),
    ("capacitor", "1fF 100V", 1e-15),
    ("inductor", "22uH 3.5A", 22e-6),
    ("resistor", "220 Ω ±1%", 220),
    ("resistor", "10kΩ 1%", 10000),
    ("resistor", "1M", 1e6),
    ("resistor", "1m", 1e-3),
])
def test_rated_values_use_only_nominal_value(kind, value, expected):
    assert resolve_value(kind, value)["parameters"]["value"] == pytest.approx(expected, rel=1e-6, abs=0)


@pytest.mark.parametrize(("kind", "value"), [
    ("capacitor", "4.7uF 100V junk"),
    ("capacitor", "4.7uF 0V"),
    ("capacitor", "4.7uF -10V"),
    ("capacitor", "4.7uF 100V 50V"),
    ("resistor", "220Ω 101%"),
    ("resistor", "220Ω -1%"),
    ("resistor", "220Ω 1% 2%"),
    ("resistor", "220F 1%"),
    ("inductor", "22uH 1e999A"),
])
def test_rejects_invalid_ratings_and_units(kind, value):
    with pytest.raises(ValueError):
        resolve_value(kind, value)


def test_port_terminal_order_is_independent_of_mapping_order():
    component = {"pins": {"1": "A", "2": "B"}}
    first = models.resolve(component, {"model": "port", "pin_map": {"b": "2", "a": "1"}})
    second = models.resolve(component, {"model": "port", "pin_map": {"a": "1", "b": "2"}})
    assert first["terminals"] == second["terminals"] == ["a", "b"]
