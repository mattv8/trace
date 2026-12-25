"""Fuse and suppressor at any ambient temperature: cold, hot from the start, and warmed up by a load.

Edges of a nanosecond force steps of picoseconds. Rounding then shows in every heat capacitance, and a run must neither
stop on it nor lose the heat. The reference integrates the heat on its own from the currents of the run.
"""

import math
from itertools import pairwise

import pytest
from power_transients_reference import FuseReference, Run, circuit, part, run, voltage

FUSE = FuseReference(0.106, 1.9, 0.0276, 1.17, ((0.53, 0.048), (0.29, 15.0)))
MELTING_RISE_K, SURGE_W = 230.0, 400.0
JUNCTION = ((0.0801, 6.92e-7), (0.178, 1.09e-5), (0.664, 1.98e-4), (2.75, 3.99e-3), (16.9, 0.173), (93.1, 6.19))
STATES = [{"id": name, "kind": "device_state", "ref": ref, "observable": name}
          for ref, name in (("F1", "melting"), ("F1", "temperature"), ("F1", "opened"), ("D1", "stress"))]
CURRENTS = [{"id": "fuse", "kind": "device_current", "ref": "F1", "observable": "fuse"},
            {"id": "clamp", "kind": "device_current", "ref": "D1", "observable": "junction"}]
EDGE_S = 1e-9
HISTORIES = ("cold", "hot", "warmed")


def protected_supplies(history: str, ambient: float, solver: dict) -> dict:
    """A 12 V supply feeds a load through the fuse; a 48 V supply runs into the suppressor. Both see fast edges.

    `cold`: both supplies rise at the start. `hot`: they have been on for ever. `warmed`: a heavier load has run for
    50 ms when the edges come.
    """
    quiet = 50e-3 if history == "warmed" else 20e-6
    stop = quiet + 100e-6
    amps = 1.0 if history == "warmed" else 0.7

    def supply(name: str, net: str, volts: float, ohm: float) -> dict:
        source = {"id": name, "net": net, "kind": "dc", "value": volts, "resistance_ohm": ohm}
        rise = {"kind": "pwl", "value": 0.0, "points": [[0.0, 0.0], [1e-6, volts], [stop, volts]]}
        return source | ({} if history == "hot" else rise)

    closed = [[quiet + start, quiet + start + 5e-6] for start in (10e-6, 30e-6, 50e-6)]
    snubber = {"id": "snubber", "net": "OUT", "kind": "dc", "value": 0.0, "resistance_ohm": 20.0,
               "contact": {"closed_s": closed, "closed_ohm": 0.01, "open_ohm": 1e9, "transition_s": EDGE_S}}
    points = [[0.0, 0.0]]
    for start in (20e-6, 40e-6, 60e-6):
        points += [[quiet + start, 0.0], [quiet + start + EDGE_S, 0.04], [quiet + start + 5e-6, 0.04],
                   [quiet + start + 5e-6 + EDGE_S, 0.0]]
    points.append([stop, 0.0])
    parts = {"F1": part("fuse0466", p="IN", n="OUT"), "C1": part("capacitor", "1uF", p="OUT", n="GND"),
             "D1": part("smaj33a", k="CLAMP", a="GND"), "C2": part("capacitor", "10nF", p="CLAMP", n="GND")}
    return circuit(parts, {
        "duration_s": stop, "step_s": stop / 200, "solver": solver, "corners": [{"id": "c", "temperature_c": ambient}],
        "probes": [voltage("CLAMP"), *CURRENTS, *STATES],
        "sources": [supply("low", "IN", 12.0, 0.2), supply("high", "CLAMP", 48.0, 100.0), snubber],
        "loads": [{"id": "load", "net": "OUT", "current": {"kind": "dc", "value": amps, "knee_v": 6.0}},
                  {"id": "pulses", "net": "CLAMP", "current": {"kind": "pwl", "value": 0.0, "knee_v": 5.0, "points": points}}]})


def _advance(levels: list[float], stages: list[tuple[float, float]], power: float, span: float) -> list[float]:
    """The heat stages after a span of constant power, exactly."""
    return [level + (share * power - level) * -math.expm1(-span / time)
            for level, (share, time) in zip(levels, stages, strict=True)]


def fuse_heat(result: Run, ambient: float, *, settled: bool) -> list[float]:
    """The melting fraction at every sample, from the current alone."""
    stages, base = FUSE._stages(), (ambient - 25.0) / MELTING_RISE_K
    full_power, amps = FUSE.fusing_a**2 * FUSE.resistance(1), result.traces["fuse"]
    heat = 0.0
    for _ in range(200 if settled else 0):
        heat = amps[0]**2 * FUSE.resistance(base + heat) / full_power
    levels, history = [share * heat for share, _ in stages], [base + heat]
    for (earlier, later), (before, after) in zip(pairwise(result.times), pairwise(amps), strict=True):
        square = (before**2 + before * after + after**2) / 3
        levels = _advance(levels, stages, square * FUSE.resistance(history[-1]) / full_power, later - earlier)
        history.append(base + sum(levels))
    return history


def junction_stress(result: Run, *, settled: bool) -> list[float]:
    """The stress index at every sample, from voltage and current."""
    amps, volts = [-value for value in result.traces["clamp"]], result.traces["CLAMP"]
    levels = [share * volts[0] * amps[0] / SURGE_W if settled else 0.0 for share, _ in JUNCTION]
    history = [sum(levels)]
    for (earlier, later), (v0, v1), (i0, i1) in zip(pairwise(result.times), pairwise(volts), pairwise(amps), strict=True):
        power = (2 * v0 * i0 + 2 * v1 * i1 + v0 * i1 + v1 * i0) / 6 / SURGE_W
        levels = _advance(levels, JUNCTION, power, later - earlier)
        history.append(sum(levels))
    return history


def check_heat(history: str, ambient: float, solver: dict) -> Run:
    """Solve one case and compare every sample of both heat states with the reference."""
    result = run(protected_supplies(history, ambient, solver))
    settled = history == "hot"
    assert result.traces["melting"] == pytest.approx(fuse_heat(result, ambient, settled=settled), abs=2e-3)
    assert result.traces["stress"] == pytest.approx(junction_stress(result, settled=settled), abs=5e-3)
    assert result.traces["temperature"] == pytest.approx([25.0 + MELTING_RISE_K * level for level in result.traces["melting"]], abs=0.01)
    assert result.traces["opened"][-1] == pytest.approx(0.0, abs=1e-6)
    return result


@pytest.mark.parametrize("solver", [{}, {"method": "gear", "reltol": 1e-6}], ids=["trap", "gear-tight"])
@pytest.mark.parametrize("ambient", [-40.0, 0.0, 25.0, 60.0, 105.0])
@pytest.mark.parametrize("history", HISTORIES)
def test_heat_follows_its_own_balance_at_every_ambient_temperature(history, ambient, solver):
    result = check_heat(history, ambient, solver)
    warm = result.traces["melting"][-1] - (ambient - 25.0) / MELTING_RISE_K
    assert warm < 0.02 if history == "cold" else warm > 0.15
    assert result.traces["stress"][-1] > (0.2 if history == "hot" else 1e-3)


def test_the_edges_really_force_tiny_steps():
    """Without them the test above would say nothing about rounding."""
    result = run(protected_supplies("hot", 60.0, {}))
    assert min(later - earlier for earlier, later in pairwise(result.times)) < 2e-10


# --- At rest ---

def _board(supply_v: float, ambient: float, solver: dict) -> dict:
    """An input with fuse, series Schottky, suppressor and an indicator, as it stands on many boards."""
    parts = {"F1": part("fuse0466", p="IN", n="FUSED"), "D1": part("ss110", a="FUSED", k="BUS"), "D2": part("smaj33a", k="BUS", a="GND"),
             "C1": part("capacitor", "10uF", p="BUS", n="GND"), "D3": part("led", a="BUS", k="LED"),
             "R1": part("resistor", "1k", p="LED", n="GND")}
    supply = {"id": "supply", "net": "IN", "kind": "pwl", "value": 0.0, "resistance_ohm": 0.1,
              "points": [[0.0, 0.0], [1e-6, supply_v], [2e-4, supply_v]]}
    return circuit(parts, {"duration_s": 2e-4, "step_s": 1e-6, "solver": solver, "sources": [supply],
                           "corners": [{"id": "c", "temperature_c": ambient}], "probes": [voltage("BUS"), *STATES[:2]]})


@pytest.mark.parametrize("solver", [{}, {"reltol": 1e-6}, {"method": "gear"}], ids=["trap", "trap-tight", "gear"])
@pytest.mark.parametrize("ambient", [-40.0, 0.0, 60.0, 105.0])
@pytest.mark.parametrize("supply_v", [0.0, 12.0])
def test_a_board_at_rest_runs_at_every_ambient_temperature(supply_v, ambient, solver):
    """An element that rests at the ambient carries no heat, so no rounding of its heat may stop the run."""
    result = run(_board(supply_v, ambient, solver))
    assert result.times[-1] == pytest.approx(2e-4)
    assert result.traces["temperature"][0] == pytest.approx(ambient, abs=1e-6)
    if supply_v == 0:
        assert max(result.traces["temperature"]) == pytest.approx(ambient, abs=1e-6)
