"""The loop with real ngspice circuits and a deterministic stand-in guest, against closed forms."""

import math
import shutil
from itertools import pairwise

import pytest
from coupling_fixtures import (
    DRIVE,
    LEVELS,
    SUPPLY,
    InvertingGuest,
    coupling,
    rc_design,
    schmitt_design,
)

from tracecad.circuits.garage import coupling as garage
from tracecad.sim import service
from tracecad.sim.firmware.circuit import BenchCircuit, _with_stops
from tracecad.sim.firmware.history import GuestRun, InputEvent, PadChange
from tracecad.sim.firmware.loop import Limits, close
from tracecad.sim.firmware.variants import REFINED, Variant

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
V, RISE, FALL = 3.3, 0.6 * 3.3, 0.4 * 3.3


def limits(horizon_s, tolerance_ns=1000):
    return Limits(horizon_ns=round(horizon_s * 1e9), until_ns=round(horizon_s * 1e9), ends_ns=round(horizon_s * 1e9), tolerance_ns=tolerance_ns, rounds=100, events=1000,
                  emulated_ns=10**13)


def relaxation_edges(resistance, capacitance, guest, horizon_s):
    """Input event times of the RC oscillator, from the exponentials alone."""
    time, voltage, edges = guest.boot_ns / 1e9, 0.0, []
    latency, drive = guest.latency_ns / 1e9, 1
    while True:
        tau = (resistance + (DRIVE["high_ohm"] if drive else DRIVE["low_ohm"])) * capacitance
        target, level = (V, RISE) if drive else (0.0, FALL)
        time += tau * math.log((voltage - target) / (level - target))
        if time >= horizon_s:
            return edges
        edges.append((time, drive))
        voltage = target + (level - target) * math.exp(-latency / tau)
        time, drive = time + latency, 1 - drive


@pytest.mark.parametrize("resistance, capacitance", [("10k", "100nF"), ("4.7k", "47nF"), ("22k", "100nF")])
def test_oscillator_edges_match_the_closed_form(resistance, capacitance):
    ohm, farad = float(resistance[:-1]) * 1e3, float(capacitance[:-2]) * 1e-9
    horizon = 6 * ohm * farad
    guest = InvertingGuest(horizon_ns=round(horizon * 1e9))
    design = rc_design(resistance, capacitance, duration_s=horizon, step_s=ohm * farad / 500)
    closure = close(guest, BenchCircuit(design, coupling(), "nominal"), limits(horizon))
    assert closure.unfinished is None
    found = [(event.at_ns / 1e9, event.value) for event in closure.shown_inputs if event.channel == "gpio34" and event.at_ns]
    expected = relaxation_edges(ohm, farad, guest, horizon)
    assert len(expected) >= 10
    assert [value for _, value in found] == [value for _, value in expected]
    # Rounding up to a nanosecond and the 1 ns pad edge add about 2 ns per edge to the solver's error.
    assert max(abs(a - b) for (a, _), (b, _) in zip(found, expected, strict=True)) < 1e-4 * ohm * farad


def test_event_error_falls_with_the_solver_step():
    guest = InvertingGuest(horizon_ns=5_000_000)
    expected = relaxation_edges(10e3, 100e-9, guest, 0.005)
    errors = []
    for step in (2e-5, 5e-6):
        circuit = BenchCircuit(rc_design(duration_s=0.005, step_s=step), coupling(), "nominal")
        closure = close(InvertingGuest(horizon_ns=5_000_000), circuit, limits(0.005, tolerance_ns=10_000))
        found = [event.at_ns / 1e9 for event in closure.shown_inputs if event.channel == "gpio34" and event.at_ns]
        errors.append(max(abs(a - b) for a, (b, _) in zip(found, expected, strict=True)))
    assert errors[1] < errors[0] / 5
    assert errors[1] < 1e-7


def test_bracket_and_bound_contain_the_closed_form_crossing():
    guest = InvertingGuest(horizon_ns=5_000_000)
    circuit = BenchCircuit(rc_design(duration_s=0.005, step_s=2e-6), coupling(), "nominal")
    closure = close(guest, circuit, limits(0.005))
    first = next(item for item in closure.observation.view.exchanges if item.event.at_ns)
    exact = relaxation_edges(10e3, 100e-9, guest, 0.005)[0][0]
    assert first.crossing.before_s - 1e-9 <= exact <= first.crossing.after_s + 1e-9
    # The input leaves its guaranteed low level at 0.4 of the supply and is guaranteed high at 0.6.
    assert first.earliest_s < exact
    assert first.latest_s == pytest.approx(exact, abs=1e-8)


def test_chip_without_an_output_still_acts_through_its_current():
    """Its own current pulls the supply below its switching level, so it turns itself off, and then on again."""
    design = rc_design(duration_s=0.002, step_s=2e-6)
    bench = design["simulation_spec"]["testbenches"][0]
    bench["sources"] = [{"id": "supply", "net": "3V3", "kind": "pwl", "value": 0, "points": [[0, 0], [1e-6, 3.3], [0.002, 3.3]],
                         "resistance_ohm": 10.0}]
    bench["loads"] = [{"net": "3V3", "capacitance_f": 1e-5}, {"net": "OUT", "resistance_ohm": 1e6}]
    chip = coupling(pins=[{"gpio": 34, "pad": "9", "input": LEVELS}],
                    supply={**SUPPLY, "on_v": 2.9, "off_v": 2.5, "current": {"on_a": 0.1, "off_a": 1e-5, "knee_v": 1.0}})
    guest = InvertingGuest()
    guest.idle = GuestRun(pads=(PadChange(0, 34, "Z", "N"),))
    guest.run = lambda inputs: guest.idle
    closure = close(guest, BenchCircuit(design, chip, "nominal"), limits(0.002))
    times = [event.at_ns / 1e9 for event in closure.inputs if event.channel == "enable"][1:]
    # 10 Ohm and 10 uF: on, the rail falls from 2.9 V towards 2.3 V. Off, it rises from 2.5 V towards 3.3 V.
    on_s, off_s = 1e-4 * math.log(0.6 / 0.2), 1e-4 * math.log(0.8 / 0.4)
    lengths = [later - earlier for earlier, later in pairwise(times)]
    assert len(lengths) >= 10
    assert lengths[::2] == pytest.approx([on_s] * len(lengths[::2]), rel=0.01)
    assert lengths[1::2] == pytest.approx([off_s] * len(lengths[1::2]), rel=0.01)
    assert closure.observation.resolution_s == 0


# The chip's own rails

def copper(name, net, back, pads, ohm):
    """Extracted copper in one net, from the port that feeds the board to the chip."""
    source, chip = pads
    limits_ = {"low": 0.8, "high": 1.5}
    return {"id": name, "net": net, "return_net": back, "anchor": "source",
            "terminals": [{"node": "source", "ref": "J1", "pad": source}, {"node": "chip", "ref": "U1", "pad": chip}],
            "branches": [{"id": f"{name}-track", "start": "source", "end": "chip", "resistance_ohm": ohm}],
            "provenance": {"board_sha256": "a" * 64, "stack_sha256": "b" * 64, "method": "calculated for this test", "temperature_c": 25.0,
                           "resistance": limits_, "lowest_hz": 0.0, "highest_hz": 1e7, "assumptions": []}}


# A feed's extraction holds the drop in its ground, too, so only one of the two nets can have an entry.
TRACKS = {"3V3": copper("feed", "3V3", "GND", ("1", "3"), 5.0), "GND": copper("ground", "GND", "3V3", ("2", "1"), 4.0)}


def fed_through_copper(net, load):
    design = rc_design(duration_s=1e-3, step_s=1e-5, loads=[load], probes=[
        {"id": "out", "kind": "voltage", "net": "OUT"}, {"id": "rail", "kind": "voltage", "net": "3V3", "at": {"ref": "U1", "pad": "3"}},
        {"id": "own-ground", "kind": "voltage", "net": "GND", "at": {"ref": "U1", "pad": "1"}}])
    design["components"].append({"ref": "J1", "value": "port", "pins": {"1": "3V3", "2": "GND"}})
    spec = design["simulation_spec"]
    spec["bindings"]["J1"] = {"model": "port", "pin_map": {"p": "1", "n": "2"}}
    spec["interconnect"] = [TRACKS[net]]
    return design


TO_GROUND, TO_SUPPLY = {"net": "OUT", "resistance_ohm": 1000.0}, {"net": "3V3", "return_net": "OUT", "resistance_ohm": 1000.0}
BEHIND_FEED_V, SUNK_A = (V - 5 * 0.1) / (1 + 5 / 1030), (V - 4 * 0.1) / (1000 + 20 + 4)


@pytest.mark.parametrize("net, drive, load, rail_v, ground_v, out_v", [
    # The current of a high output comes through the feed, and returns through the load.
    ("3V3", "1", TO_GROUND, BEHIND_FEED_V, 0.0, BEHIND_FEED_V * 1000 / 1030), ("3V3", "0", TO_SUPPLY, V - 5 * 0.1, 0.0, V * 20 / 1020),
    ("GND", "1", TO_GROUND, V, 4 * 0.1, V * 1000 / 1030), ("GND", "0", TO_SUPPLY, V, 4 * (0.1 + SUNK_A), 4 * (0.1 + SUNK_A) + 20 * SUNK_A)])
def test_output_stays_between_the_rails_of_its_chip(net, drive, load, rail_v, ground_v, out_v):
    """Found in review: with copper in the supply an output rose above its own chip. The chip takes 0.1 A through the track."""
    chip = coupling(supply={**SUPPLY, "on_v": 1.0, "off_v": 0.9, "ground_pad": "1", "current": {"on_a": 0.1, "off_a": 1e-5, "knee_v": 1.0}})
    found = BenchCircuit(fed_through_copper(net, load), chip, "nominal").solve(
        GuestRun((PadChange(0, 18, drive, "N"),)), (InputEvent(0, "enable", 1),))
    traces = {trace["name"]: trace["values"] for trace in found.solution.wave["traces"]}
    settled = slice(len(traces["out"]) // 2, None)
    out, rail, ground, supply = (traces[name][settled] for name in ("out", "rail", "own-ground", "chip-supply"))
    assert all(low - 1e-6 <= value <= high + 1e-6 for low, value, high in zip(ground, out, rail, strict=True))
    assert supply == pytest.approx([high - low for high, low in zip(rail, ground, strict=True)], abs=1e-6)
    assert (rail[-1], ground[-1], out[-1]) == pytest.approx((rail_v, ground_v, out_v), abs=1e-3)


def test_positions_of_the_rails_change_nothing_without_copper():
    pad = {"id": "p", "net": "OUT", "supply_net": "3V3", **DRIVE, "edge_s": 1e-9, "states": [{"time_s": 0.0, "level": "1"}]}
    placed = {"supply_at": {"ref": "U1", "pad": "3"}, "return_at": {"ref": "U1", "pad": "1"}}
    decks = [service.solve(rc_design(duration_s=1e-4, step_s=1e-5, pads=[item]), {"bench": "b", "corner": "nominal"}).compiled["deck"]
             for item in (pad, pad | placed, pad | placed | {"return_net": "GND"})]
    assert decks[0] == decks[1] == decks[2]
    with pytest.raises(ValueError, match="UNKNOWN_PAD: U1.30 is not on 3V3"):
        service.solve(rc_design(pads=[pad | {"supply_at": {"ref": "U1", "pad": "30"}}]), {"bench": "b", "corner": "nominal"})


@pytest.mark.parametrize("sources", [
    [{"id": "s", "net": "3V3", "kind": "pulse", "value": 3.3, "low": 0.0, "width_s": 5e-324, "period_s": 5e-324}],
    [{"id": f"s{number}", "net": net, "kind": "pulse", "value": 3.3, "low": 0.0, "width_s": 3e-7, "period_s": 1e-6}
     for number, net in enumerate(("3V3", "OUT", "SENSE"))]])
def test_pulses_are_counted_before_they_are_listed_and_all_together(sources):
    """Found in review: the number of the first ones is no integer any more. Of the others, each source alone would do."""
    design = rc_design(duration_s=0.02, step_s=1e-5, sources=sources)
    with pytest.raises(ValueError, match="PULSES: the bench has .* pulses in its run, and a coupled one can have"):
        BenchCircuit(design, coupling(), "nominal").solve(InvertingGuest().idle, ())


def largest_step(observation):
    return max(later - earlier for earlier, later in pairwise(observation.times))


def test_finer_solution_divides_the_step_and_leaves_room_for_edges_and_stops():
    guest = InvertingGuest()
    short, long = rc_design(duration_s=0.01, step_s=1e-5), rc_design(duration_s=1.0, step_s=5e-5)
    finer = BenchCircuit(short, coupling(step_ratio=4.0), "nominal", REFINED).solve(guest.idle, ())
    assert largest_step(finer) == pytest.approx(2.5e-6, rel=1e-3)
    # A quarter of this step would need 80 000 samples for the steps alone.
    limited = BenchCircuit(long, coupling(step_ratio=4.0), "nominal", REFINED).solve(guest.idle, ())
    assert largest_step(limited) == pytest.approx(1 / 60_000, rel=1e-3)


def test_stops_keep_clear_of_the_pads_edges_and_of_each_other():
    """The solver stops at the end of the run anyway, and something abrupt right after it asks for a stop at nearly the same time."""
    states = [{"time_s": 0.0, "level": "Z"}, {"time_s": 1e-3, "level": "1"}]
    pad = {"id": "p", "net": "OUT", "supply_net": "3V3", **DRIVE, "edge_s": 1e-9, "states": states}
    stopping = _with_stops(pad, [2e-3, 2e-3 + 1e-12, 1e-3 - 1e-10, 5e-4, 2.5e-3])
    assert stopping["states"] == [states[0], {"time_s": 5e-4, "level": "Z"}, states[1], {"time_s": 2e-3, "level": "1"}, {"time_s": 2.5e-3, "level": "1"}]
    line = garage._with_stops([(0.0, 0.0), (1.0, 1.0), (2.0, 1.0)], [0.5, 0.5 + 1e-9, 1.0, 1.5])
    assert line == [(0.0, 0.0), (0.5, 0.5), (1.0, 1.0), (1.5, 1.0), (2.0, 1.0)]


@pytest.mark.parametrize("sign, solutions", [(1, 1), (-1, 2)])
def test_moved_circuit_looks_for_its_abrupt_events_where_they_moved_to(monkeypatch, sign, solutions):
    """There are dozens of moved circuits for every loop, and an event that is not where the stops are costs a second solution.
    If every other output moves the other way, the capacitor has more or less time to charge, and the guess is wrong."""
    design = schmitt_design(5e-5, duration_s=0.04)
    design["simulation_spec"]["testbenches"][0]["initial_v"] = {"CAP": 0.0, "PLUS": 0.0}
    chip = coupling(tolerance_s=2e-6)
    base = BenchCircuit(design, chip, "nominal")
    closed = close(InvertingGuest(boot_ns=1_000_000, latency_ns=100_000, horizon_ns=40_800_000), base, limits(0.04, tolerance_ns=2000))
    solve, solved = service.solve, []
    monkeypatch.setattr(service, "solve", lambda *arguments: solved.append(1) or solve(*arguments))
    moves = {entry: 2000 * sign ** entry[1] for entry in base._boundary.kinds(closed.run)}
    moved = BenchCircuit(design, chip, "nominal", Variant("moved", moves=moves))
    moved.follow(base)
    edges, now = (item.view.exchanges for item in (closed.observation, moved.solve(closed.run, closed.inputs)))
    assert len(solved) == solutions
    assert len(edges) == len(now) >= 6
    shifts = [after.time_s - before.time_s for before, after in zip(edges, now, strict=True) if before.crossing]
    assert max(map(abs, shifts)) > 1e-6
    # Solved from scratch, the events are at the same times.
    fresh = BenchCircuit(design, chip, "nominal", Variant("moved", moves=moves)).solve(closed.run, closed.inputs).view.exchanges
    assert [item.time_s for item in now] == pytest.approx([item.time_s for item in fresh], abs=5e-7)


def test_bench_without_room_for_a_finer_solution_is_refused():
    with pytest.raises(ValueError, match="REFINEMENT"):
        BenchCircuit(rc_design(duration_s=1.0, step_s=2e-5), coupling(), "nominal", REFINED)


def test_coupled_bench_passes_extended_solve_limit_while_ordinary_runs_keep_default(monkeypatch):
    from tracecad.sim.backends import ngspice

    original_run = ngspice.subprocess.run
    observed_timeouts = []

    def record_run(command, **kwargs):
        if "circuit.cir" in command:
            cpu_arg = command[command.index(ngspice.LIMITED_EXEC) + 1]
            observed_timeouts.append((cpu_arg, kwargs.get("timeout")))
        return original_run(command, **kwargs)

    monkeypatch.setattr(ngspice.subprocess, "run", record_run)
    design = rc_design(duration_s=1e-4, step_s=1e-5)
    guest = InvertingGuest()

    service.run(design, {"bench": "b", "corner": "nominal"})
    BenchCircuit(design, coupling(), "nominal").solve(guest.idle, ())
    BenchCircuit(design, coupling(), "nominal", REFINED).solve(guest.idle, ())

    assert observed_timeouts[0] == ("20", 20.0)
    assert all(cpu_arg == "120" and wall_s == 120.0 for cpu_arg, wall_s in observed_timeouts[1:])
    assert len(observed_timeouts) >= 3
