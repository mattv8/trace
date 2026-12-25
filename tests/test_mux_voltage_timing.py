"""The TPS2116 must time the whole transfer while the selected input slews."""

import math
import shutil
from bisect import bisect_left
from itertools import pairwise

import pytest
from mux_campaign import Circuit, at, solve

REQUEST = 10e-6
EDGE = (REQUEST - 1e-12, REQUEST + 1e-12)
RAMP_START = REQUEST + 10e-9


def completion(request: float, ramp: float, delays: tuple[float, float], *, start: float = RAMP_START) -> float:
    """Invert ∫dt/D(Vin) = 1. The pin is ideal and D is linear between 1.8 and 3.3 V."""
    first, last = delays
    end = start + ramp
    slope = (last - first) / ramp
    if request > start:  # A cancelled transfer restarts partway through the same ramp.
        first += slope * (request - start)
        start = request
    remaining = 1 - (start - request) / first
    # A short slew ends before conduction. Spend the remaining phase at the final rate.
    ramp_phase = math.log(last / first) / slope
    if remaining >= ramp_phase:
        return end + (remaining - ramp_phase) * last
    elapsed = first * math.expm1(slope * remaining) / slope
    assert 0 < elapsed < ramp
    return start + elapsed


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("pins", [(1.8, 3.3), (3.3, 1.8)], ids=["rising", "falling"])
@pytest.mark.parametrize("ramp, delays, declared", [
    (20e-6, (17.7e-6, 6.2e-6), {}),
    (250e-6, (1e-3, 0.5e-6), {"switchover_delay_1v8": 1e-3, "switchover_delay": 0.5e-6,
                              "switchover_delay_5v": 30e-6, "reverse_response": 10e-9}),
], ids=["defaults", "high-ratio"])
def test_warm_transfer_times_the_changing_input(method, pins, ramp, delays, declared):
    start, end = pins
    supply = ((0., start), (RAMP_START, start), (RAMP_START + ramp, end))
    wave = solve(Circuit(
        (supply, 0.), (0., 0.), 0., kind="tps2116", mode=3.3,
        pr1=((0., 0.), (EDGE[0], 0.), (EDGE[1], 2.)), held=(1.2, 0.), load_ohm=100.,
        declared=declared, duration_s=600e-6, step_s=200e-6, solver={"method": method, "reltol": 1e-5},
    ))
    onset = next((i for i, amps in enumerate(wave.currents[0]) if amps > 1e-6), None)
    assert onset is not None and onset > 0, "IN1 never started feeding the warm output"
    assert wave.pr1[0] < 1 and wave.pr1[onset] > 1
    for i in range(onset + 1):
        time = wave.time[i]
        fraction = min(1., max(0., (time - RAMP_START) / ramp))
        assert abs(wave.inputs[0][i] - (start + fraction * (end - start))) < 1e-9
        assert time >= EDGE[0] or wave.pr1[i] < 1
        assert time <= EDGE[1] or wave.pr1[i] > 1
        assert wave.mode[i] > 1 and 1 < wave.out[i] < wave.inputs[0][i]
        assert abs(wave.currents[1][i]) <= 1e-6

    # Cover every request time on the edge, including its effect on phase before the ramp.
    ordered = delays if start < end else delays[::-1]
    earliest, latest = (completion(t, ramp, ordered) for t in EDGE)
    before, after = wave.time[onset - 1:onset + 1]
    assert after >= earliest, ("early", before, after, earliest)
    assert before >= latest, ("lower bound unresolved", before, after, latest)
    assert after <= EDGE[0] + 1.01 * (earliest - EDGE[0]), ("upper bound", before, after, earliest)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_repeated_warm_transfers_complete_within_the_slew_timing_bounds(record_property):
    ramp = 250e-6
    delays = (1e-3, 0.5e-6)
    requests = [REQUEST + index * 320e-6 for index in range(6)]
    priority = [(0.0, 0.0)]
    supply = [(0.0, 1.8)]
    for request in requests:
        ramp_start = request + 10e-9
        priority.extend(((request - 1e-12, 0.0), (request + 1e-12, 2.0),
                         (request + 280e-6, 2.0), (request + 280.01e-6, 0.0)))
        supply.extend(((ramp_start, 1.8), (ramp_start + ramp, 3.3),
                       (request + 300e-6, 3.3), (request + 301e-6, 1.8)))

    stop = requests[-1] + 310e-6
    wave = solve(Circuit(
        (tuple(supply), 0.0), (0.0, 0.0), 0.0, kind="tps2116", mode=3.3,
        pr1=tuple(priority), held=(1.2, 0.0), load_ohm=100.0, duration_s=stop, step_s=200e-6,
        declared={"switchover_delay_1v8": delays[0], "switchover_delay": delays[1],
                  "switchover_delay_5v": 30e-6, "reverse_response": 10e-9},
        solver={"method": "gear", "reltol": 1e-5},
    ))
    assert math.isclose(wave.time[-1], stop, rel_tol=1e-12), (wave.time[-1], stop)
    onsets = [index for index, (before, after) in enumerate(pairwise(wave.currents[0]), 1)
              if before <= 1e-6 < after]
    assert len(onsets) == len(requests), f"expected six fresh onsets, measured {len(onsets)}"
    assert max(map(abs, wave.currents[1])) <= 1e-6

    findings = []
    for request, onset in zip(requests, onsets, strict=True):
        edge_left, edge_right = request - 1e-12, request + 1e-12
        first = bisect_left(wave.time, edge_left) - 1
        assert first >= 0 and wave.pr1[first] < 1 and abs(wave.currents[0][first]) <= 1e-6
        before, after = wave.time[onset - 1:onset + 1]
        assert edge_right <= before < after < request + 280e-6
        assert all(level > 1 for level in wave.pr1[bisect_left(wave.time, edge_right):onset + 1])

        offset = request - REQUEST
        earliest, latest = (offset + completion(edge - offset, ramp, delays) for edge in (edge_left, edge_right))
        upper = edge_left + 1.01 * (earliest - edge_left)
        record_property("request_onset_s", (request, before, after, earliest, latest, upper))
        if after < earliest:
            findings.append(("early", request, before, after, earliest))
        elif before < latest:
            findings.append(("lower bound unresolved", request, before, after, latest))
        if after > upper:
            findings.append(("upper bound", request, before, after, upper))
    assert not findings, findings


def check_fresh_transfer(circuit: Circuit, delays: tuple[float, float]) -> None:
    """One warm onset, timed from the final PR1 edge even if earlier requests were cancelled."""
    wave = solve(circuit)
    assert wave.time[0] == 0 and math.isclose(wave.time[-1], circuit.duration_s, rel_tol=1e-12)
    primary, secondary = wave.currents
    assert max(map(abs, secondary)) <= 1e-6
    onset = next((i for i, current in enumerate(primary) if current > 1e-6), None)
    assert onset is not None and onset > 0
    assert max(map(abs, primary[:onset])) <= 1e-6 and min(primary[onset:]) > 1e-6

    supply = circuit.supply[0]
    assert isinstance(supply, tuple) and isinstance(circuit.pr1, tuple)
    assert all(abs(at(supply, t) - v) < 1e-9 for t, v in zip(wave.time, wave.inputs[0], strict=True))
    assert min(wave.mode) > 1 and all(1 < out < pin for out, pin in zip(wave.out, wave.inputs[0], strict=True))
    for (t, level), (end, following) in pairwise(circuit.pr1):
        if level == following:
            readings = wave.pr1[bisect_left(wave.time, t):bisect_left(wave.time, end)]
            assert readings and all((v > 1) == (level > 1) for v in readings)
    (left, _), (right, _) = circuit.pr1[-2:]
    assert min(wave.pr1[bisect_left(wave.time, right):]) > 1
    (_, _), (start, _), (end, _) = supply
    earliest, latest = (completion(t, end - start, delays, start=start) for t in (left, right))
    before, after = wave.time[onset - 1:onset + 1]
    upper = earliest + 0.01 * (earliest - right)
    assert before > latest, ("early or unresolved", before - latest, before, after)
    assert after < upper, ("late or unresolved", upper - after, before, after)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("first,last", [(1e-3, 1e-7), (1e-7, 1e-3)], ids=["long-first", "short-first"])
@pytest.mark.parametrize("slew", [4.8e-12, 5e-12])
def test_gear_completes_a_sharp_delay_change_after_a_steady_interval(first, last, slew):
    request = 0.1 * first
    change = request + 0.4 * first
    supply = ((0., 1.8), (change, 1.8), (change + slew, 3.3))
    check_fresh_transfer(Circuit(
        (supply, 0.), (0., 0.), 0., kind="tps2116", mode=3.3, held=(1.4, 0.), load_ohm=100.,
        pr1=((0., 0.), (request, 0.), (request + 5e-12, 2.)), solver={"method": "gear"},
        declared={"switchover_delay_1v8": first, "switchover_delay": last,
                  "switchover_delay_5v": 8e-6, "reverse_response": 10e-9},
        duration_s=request + first + last, step_s=max(first, last) / 3,
    ), (first, last))


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("factor", [0.95, 1., 1.05])
def test_a_small_slew_near_one_full_observer_turn_is_not_missed(method, factor):
    # These fixed pin levels span one turn and can look stationary in a single 10 µs step.
    low, high = 3.1682432432432432, 3.1693074625939097
    start = REQUEST + 11e-6
    supply = ((0., low), (start, low), (start + factor * 10e-6, high))
    delays = tuple(4e-6 + (3.3 - pin) * (300e-6 - 4e-6) / 1.5 for pin in (low, high))
    check_fresh_transfer(Circuit(
        (supply, 0.), (0., 0.), 0., kind="tps2116", mode=3.3, held=(1.2, 0.), load_ohm=100.,
        pr1=((0., 0.), (EDGE[0], 0.), (EDGE[1], 2.)), solver={"method": method, "reltol": 1e-5},
        declared={"switchover_delay_1v8": 300e-6, "switchover_delay": 4e-6,
                  "switchover_delay_5v": 400e-6, "reverse_response": 10e-9},
        duration_s=200e-6, step_s=10e-6,
    ), delays)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_gear_resolves_the_onset_during_a_ten_thousand_fold_delay_ramp():
    supply = ((0., 1.8), (RAMP_START, 1.8), (RAMP_START + 250e-6, 3.3))
    check_fresh_transfer(Circuit(
        (supply, 0.), (0., 0.), 0., kind="tps2116", mode=3.3, held=(1.2, 0.), load_ohm=100.,
        pr1=((0., 0.), (EDGE[0], 0.), (EDGE[1], 2.)), solver={"method": "gear", "reltol": 1e-5},
        declared={"switchover_delay_1v8": 1e-3, "switchover_delay": 1e-7,
                  "switchover_delay_5v": 30e-6, "reverse_response": 10e-9},
        duration_s=600e-6, step_s=200e-6,
    ), (1e-3, 1e-7))


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("method", ["trap", "gear"])
def test_each_cancellation_discards_the_elapsed_delay_on_a_moving_input(method):
    supply = ((0., 1.8), (RAMP_START, 1.8), (RAMP_START + 20e-6, 3.3))
    priority = [(0., 0.), (EDGE[0], 0.), (EDGE[1], 2.)]
    for cancel in (12e-6, 14e-6, 16e-6):
        retry = cancel + 25e-9
        priority.extend(((cancel - 1e-12, 2.), (cancel + 1e-12, 0.), (retry - 1e-12, 0.), (retry + 1e-12, 2.)))
    check_fresh_transfer(Circuit(
        (supply, 0.), (0., 0.), 0., kind="tps2116", mode=3.3, held=(1.2, 0.), load_ohm=100.,
        pr1=tuple(priority), duration_s=600e-6, step_s=200e-6, solver={"method": method, "reltol": 1e-5},
    ), (17.7e-6, 6.2e-6))
