"""The exact first instant that the start tests compare with, against circuits that can be worked out by hand."""

import pytest
from first_instant import Element, voltages


def test_coils_share_a_voltage_by_their_inductance():
    row = [Element("voltage", "in", "0", 12.0), Element("coil", "in", "joint", 10e-6), Element("coil", "joint", "0", 30e-6)]
    assert voltages(row)["joint"] == pytest.approx(9.0, abs=1e-12)
    more = [*row, Element("voltage", "b", "0", 3.0), Element("coil", "b", "joint", 20e-6)]
    assert voltages(more)["joint"] == pytest.approx((12 / 10 + 3 / 20) / (1 / 10 + 1 / 20 + 1 / 30), abs=1e-12)


def test_no_current_flows_through_a_resistor_behind_an_empty_coil():
    row = [Element("voltage", "in", "0", 12.0), Element("coil", "in", "out", 1e-9), Element("resistor", "out", "0", 1e8)]
    assert voltages(row)["out"] == pytest.approx(0.0, abs=1e-11)


def test_a_capacitor_keeps_its_voltage_and_a_source_its_current():
    row = [Element("voltage", "a", "b", 2.0), Element("resistor", "b", "0", 100.0), Element("current", "0", "a", 1e-3), Element("coil", "a", "0", 1.0)]
    assert voltages(row) == pytest.approx({"a": 2.1, "b": 0.1}, abs=1e-12)


def test_a_node_without_any_way_is_named_open():
    with pytest.raises(ValueError, match="leaves a voltage open"):
        voltages([Element("resistor", "a", "b", 1.0), Element("voltage", "c", "0", 1.0)])
