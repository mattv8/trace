"""Voltages along a net: exact where the circuit knows them, and following resistance and inductance in between."""

import json
import tracemalloc
from pathlib import Path

import numpy as np
import pytest

from tracecad.fields.board import Board
from tracecad.fields.conduction import Copper
from tracecad.fields.currents import resistive_flows
from tracecad.fields.picture import Picture
from tracecad.fields.voltage import NetVoltage, net_voltage
from tracecad.sim.parasitics.stack import Stackup

PLANE_FEED = Path(__file__).parents[1] / "examples/interconnect/plane-feed"
J1, J2, C1 = ("J1", "1"), ("J2", "1"), ("C1", "1")


@pytest.fixture(scope="module")
def feed():
    design, stack = json.loads((PLANE_FEED / "design.json").read_text()), Stackup(**json.loads((PLANE_FEED / "stack.json").read_text()))
    copper = Copper(Board.read(design, PLANE_FEED / "board.kicad_pcb", stack), 0.25)
    steady, surge = np.array([1.1, 0.0, 2.0]), np.array([0.0, 0.7, 0.0])
    nets, course, _ = resistive_flows(copper, {"V5": {J1: steady, J2: -steady - surge, C1: surge}}, [])
    return copper, nets[0], course


def test_every_known_pad_has_the_voltage_of_the_circuit(feed):
    copper, net, course = feed
    known = {J1: np.array([5.0, 5.1, 5.0]), J2: np.array([4.92, 4.7, 4.9]), C1: np.array([4.97, 5.3, 4.91])}
    voltage = net_voltage(copper, net, course, known, J1)
    for pin, volts in known.items():
        np.testing.assert_allclose(voltage.at_pad(pin), volts, atol=1e-6)
    assert voltage.state == "ok"


def test_without_copper_in_the_circuit_only_the_resistive_drop_shows(feed):
    copper, net, course = feed
    voltage = net_voltage(copper, net, course, {J1: np.full(3, 5.0)}, J1)
    drop = 5.0 - voltage.at_pad(J2)[0]
    flow = net.flow.pad_volts[J1] - net.flow.pad_volts[J2]
    assert drop == pytest.approx(float(flow @ course[net.columns][:, 0]))
    assert voltage.state == "approximate"


def test_the_drop_falls_steadily_along_the_feed(feed):
    copper, net, course = feed
    voltage = net_voltage(copper, net, course, {J1: np.full(3, 5.0), J2: np.full(3, 4.9), C1: np.full(3, 4.95)}, J1)
    volts = np.concatenate([shape @ voltage.course[:, 0] for shape in voltage.meshes])
    assert 4.9 - 1e-6 <= volts.min() and volts.max() <= 5 + 1e-6


def test_errors_of_many_nets_are_weighed_in_little_memory():
    """Every net counts its even voltage against the largest one, and its drops against its own largest drop."""
    count, random = 200, np.random.default_rng(1)
    course, found = random.normal(size=(3 * count, 50)), []
    for index in range(count):
        shapes = np.column_stack([np.ones(200), random.normal(size=(200, 2))])
        columns = slice(3 * index, 3 * index + 3)
        found.append((NetVoltage(f"N{index}", None, "ok", [shapes], [], {}, course[columns]), None, columns))
    tracemalloc.start()
    metric = Picture._volt_metric(found, course)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert peak < 64 * 2**20  # Rows over the patterns of all nets take 184 MiB, and their copy as much again.

    mixture = random.normal(size=len(course))
    most, expected = np.abs(course[::3]).max(), 0.0
    for voltage, _, columns in found:
        drops = voltage.meshes[0][:, 1:]
        even, *others = mixture[columns]
        expected += (even / (1e-3 * most)) ** 2 + ((drops @ others) ** 2).mean() / (1e-2 * np.abs(drops @ voltage.course[1:]).max()) ** 2
    assert np.linalg.norm(metric.root.T @ mixture) == pytest.approx(expected**0.5)
