import pytest

from tracecad.firmware.pins import format_pin, is_port_named_target, target_gpios


@pytest.mark.parametrize(("target", "gpio", "name"), [
    ("stm32f411ceu6", 0, "PA0"), ("stm32f411ceu6", 5, "PA5"),
    ("stm32f411ceu6", 16, "PB0"), ("stm32f411ceu6", 45, "PC13"),
    ("stm32f411ceu6", 112, "PH0"), ("stm32f411ceu6", 113, "PH1"),
    ("nrf52840", 0, "P0.00"), ("nrf52840", 13, "P0.13"),
    ("nrf52840", 34, "P1.02"), ("nrf52840", 47, "P1.15"),
    ("esp32-c6-mini-1-n4", 5, "GPIO5"), ("esp32", 39, "GPIO39"),
    ("stm32", 128, "GPIO128"), (None, -1, "GPIO-1"),
])
def test_format_pin(target, gpio, name):
    assert format_pin(target, gpio) == name


def test_target_sets():
    assert len(target_gpios("stm32f411ceu6")) == 36
    assert {0, 45, 112, 113} <= target_gpios("stm32f411ceu6")
    assert target_gpios("esp32-c6-mini-1-n4") == frozenset([*range(10), *range(12, 24)])
    assert target_gpios("esp32") == frozenset(range(40))
    assert is_port_named_target("stm32f411ceu6")
    assert is_port_named_target("nrf52840")
    assert not is_port_named_target("esp32")
