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
)

from tracecad.sim.firmware.circuit import BenchCircuit
from tracecad.sim.firmware.history import GuestRun, PadChange
from tracecad.sim.firmware.loop import Limits, close
from tracecad.sim.firmware.variants import REFINED

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
V, RISE, FALL = 3.3, 0.6 * 3.3, 0.4 * 3.3


def limits(horizon_s, tolerance_ns=1000):
    return Limits(horizon_ns=round(horizon_s * 1e9), tolerance_ns=tolerance_ns, rounds=100, events=1000,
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
    found = [(event.at_ns / 1e9, event.value) for event in closure.inputs if event.channel == "gpio34" and event.at_ns]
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
        found = [event.at_ns / 1e9 for event in closure.inputs if event.channel == "gpio34" and event.at_ns]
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


def test_bench_without_room_for_a_finer_solution_is_refused():
    with pytest.raises(ValueError, match="REFINEMENT"):
        BenchCircuit(rc_design(duration_s=1.0, step_s=2e-5), coupling(), "nominal", REFINED)
