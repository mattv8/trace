"""The TPS2116 must time the whole transfer while the selected input slews."""

import math
import shutil
from bisect import bisect_left
from itertools import pairwise

import pytest
from mux_campaign import Circuit, solve

REQUEST = 10e-6
EDGE = (REQUEST - 1e-12, REQUEST + 1e-12)
RAMP_START = REQUEST + 10e-9


def completion(request: float, ramp: float, delays: tuple[float, float]) -> float:
    """Invert ∫dt/D(Vin) = 1. The pin is ideal and D is linear between 1.8 and 3.3 V."""
    first, last = delays
    remaining = 1 - (RAMP_START - request) / first
    slope = (last - first) / ramp
    elapsed = first * math.expm1(slope * remaining) / slope
    assert 0 < elapsed < ramp
    return RAMP_START + elapsed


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
