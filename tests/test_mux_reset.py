"""A fresh delay and cold start cannot inherit a partial reset from the previous path."""

import math
import random
from dataclasses import replace
from itertools import pairwise

import pytest
from mux_campaign import Circuit, Wave, random_storm, solve

from tracecad.sim import service


def refined(circuit: Circuit) -> Circuit:
    return replace(circuit, solver=circuit.solver | {"reltol": 1e-5, "max_step_s": circuit.step_s / 20})


TRANSFER = random_storm(random.Random("storms 405353"))
FINE = refined(TRANSFER)
REBOUND = random_storm(random.Random("storms 407749"))


@pytest.fixture(scope="module", params=[
    pytest.param(TRANSFER, id="original"),
    pytest.param(replace(FINE, declared=FINE.declared | {"restart_voltage": 1.0041}), id="threshold"),
    pytest.param(replace(FINE, load_ohm=9.607), id="faster-discharge"),
    pytest.param(replace(FINE, load_ohm=9.57), id="cold"),
])
def transfer(request):
    circuit = request.param
    return circuit, solve(circuit)


def test_no_backflow_to_the_higher_supply_while_the_ramp_resets(transfer):
    circuit, wave = transfer
    assert wave.inputs[0][-1] > wave.out[-1]
    assert wave.currents[0][-1] > 0
    # The series resistor measures the same current independently of the part.
    supply = circuit.input_levels[0]
    assert min((supply - pin) / circuit.ohm[0] for pin in wave.inputs[0]) >= -1e-9
    assert min(wave.currents[0]) >= -1e-9


def test_cold_restart_gets_the_entire_lead_before_the_ramp(transfer):
    circuit, wave = transfer
    p = circuit.parameters
    off = wave.time[wave.currents[1].index(0)]
    first = next(i for i, current in enumerate(wave.currents[0]) if current > 0)
    elapsed = wave.time[first] - off
    # The same near-boundary circuit can stay warm on the other solver.
    if elapsed <= 1.01 * p["switchover_delay"]:
        assert wave.out[first - 1] >= p["restart_voltage"]
        assert min(wave.out) > 0.99 * p["restart_voltage"]
        return
    assert wave.out[first - 1] < p["restart_voltage"]
    # On the rising rail the output plus the drop across the path gives the
    # ramp ceiling. Extrapolate that straight line back to its start.
    lead = p["startup_delay"] - p["startup_rise"] / 8
    ramp = p["startup_rise"] / 0.8
    starts = []
    for time, out, pin, current in zip(wave.time, wave.out, wave.inputs[0], wave.currents[0], strict=True):
        fraction = (out + current * p["on_resistance"]) / pin
        if current > 0 and 0.25 < fraction < 0.85:
            starts.append(time - off - p["switchover_delay"] - fraction * ramp)
    assert starts
    assert min(starts) >= 0.99 * lead
    assert max(starts) <= 1.01 * lead


@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("startup", [100e-6 + 100e-12, math.nextafter(100e-6, math.inf)])
def test_cold_start_near_zero_lead_keeps_both_published_crossings(method, startup):
    """The intercept may be shorter than a solver step. It must not give the ramp a head start."""
    request, edge, delay, rise = 1.5e-3, 5e-12, 8e-3, 800e-6
    select = ((0.0, 0.0), (request, 0.0), (request + edge, 2.0))
    circuit = Circuit((3.3, 0.0), (0.0, 0.0), 0.0, mode=3.3, load_ohm=100.0, pr1=select, held=(0.0, 0.0),
                      declared={"switchover_delay": delay, "reverse_response": 10e-9,
                                "startup_delay": startup, "startup_rise": rise},
                      duration_s=request + delay + startup + 1.1 * rise / 0.8, step_s=delay / 3,
                      solver={"method": method})
    wave = solve(circuit)
    # OUT is clamped at zero. The drop across the path measures the ramp ceiling.
    origin = request + edge / 2 + delay
    fractions = [amps * circuit.parameters["on_resistance"] / 3.3 for amps in wave.currents[0]]
    assert not any(wave.currents[1])
    assert all(amps == 0 for time, amps in zip(wave.time, wave.currents[0], strict=True) if time < origin)
    assert fractions[-1] == pytest.approx(1.0)
    for share, expected in ((0.1, startup), (0.9, startup + rise)):
        # Check the measured slope on both sides of each crossing, even on a sparse grid.
        after = next(i for i, fraction in enumerate(fractions) if fraction >= share)
        for i in (after - 1, after):
            assert 0 < fractions[i] < 1
            assert wave.time[i] - origin == pytest.approx(expected + (fractions[i] - share) * rise / 0.8,
                                                          abs=0.01 * startup)


@pytest.mark.parametrize("method", ["trap", "gear"])
def test_brief_deselection_restarts_a_partial_cold_ramp(method):
    """The first ramp reaches 40 %. The next one starts from the empty rail after a fresh delay."""
    start, edge, delay = 50e-6, 5e-12, 10e-6
    cancel = start + delay + 400e-6
    retry = cancel + 125e-9
    select = ((0.0, 0.0), (start, 0.0), (start + edge, 2.0), (cancel, 2.0),
              (cancel + edge, 0.0), (retry, 0.0), (retry + edge, 2.0))
    circuit = Circuit((3.3, 0.0), (0.0, 0.0), 0.0, mode=3.3, pr1=select, held=(0.0, 0.0), load_ohm=100.0,
                      declared={"switchover_delay": delay, "reverse_response": 20e-6,
                                "startup_delay": 100e-6 + 100e-12, "startup_rise": 800e-6},
                      duration_s=retry + delay + 2.5e-3, step_s=0.5e-3, solver={"method": method})
    wave = solve(circuit)
    origin = retry + edge / 2 + delay
    full = 3.3 / circuit.parameters["on_resistance"]
    samples = list(zip(wave.time, wave.currents[0], strict=True))
    assert max(i for t, i in samples if t < retry) == pytest.approx(0.4 * full, rel=0.01)
    assert retry < next(t for t, i in samples if t >= retry and i > 0) <= origin + 0.01 * delay
    assert all(i == 0 for t, i in samples if retry <= t < origin)
    # On the 1 ms linear ramp, the voltage drop gives the elapsed fraction directly.
    intercepts = [t - origin - i / full * 1e-3 for t, i in samples if t >= origin and 0.1 * full < i < 0.9 * full]
    assert intercepts and max(abs(t - 100e-12) for t in intercepts) <= 0.01 * delay
    assert wave.currents[0][-1] == pytest.approx(full)
    assert not any(wave.currents[1])


def warm_gaps(wave: Wave, threshold: float):
    """After IN2 comes back, applying its load repeatedly gives the choice to IN1."""
    secondary = wave.currents[1]
    edges = [i for i in range(1, len(secondary)) if bool(secondary[i - 1]) != bool(secondary[i])]
    for off, on in pairwise(edges):
        if secondary[off] == 0 and min(wave.out[off:on]) > threshold and min(wave.inputs[1][off:on]) > max(wave.inputs[0][off:on]):
            yield wave.time[on] - wave.time[off]


@pytest.mark.parametrize("circuit", [REBOUND, refined(REBOUND)], ids=["original", "finer"])
def test_every_reselection_after_the_input_rebounds_gets_a_full_gap(circuit):
    wave = solve(circuit)
    assert all(first == 0 or second == 0 for first, second in zip(*wave.currents, strict=True))
    gaps = list(warm_gaps(wave, circuit.parameters["restart_voltage"]))
    assert len(gaps) > 10
    delay = circuit.parameters["switchover_delay"]
    assert min(gaps) >= delay
    assert max(gaps) <= 1.01 * delay


@pytest.mark.parametrize("kind", ["power_mux", "tps2116"])
@pytest.mark.parametrize("path", [1, 2])
@pytest.mark.parametrize("offset_ns", [-0.4, -0.2, 0, 0.2, 0.4, 100])
@pytest.mark.parametrize(("before", "after"), [(1.01, 0.99), (0.99, 1.01), (0.99, 1.0)])
def test_restart_latches_before_the_first_current(kind, path, offset_ns, before, after):
    """A 2 ns edge just before turn-on sets the choice. The same edge 100 ns later must not change it."""
    center = 56.2106979e-6 + offset_ns * 1e-9
    rail = ((0.0, before), (center - 1e-9, before), (center + 1e-9, after))
    start, end = (0.0, 2.0) if path == 1 else (2.0, 0.0)
    select = ((0.0, start), (50e-6, start), (50.01e-6, end))
    supplies = (3.3, 0.0) if path == 1 else (0.0, 3.3)
    circuit = Circuit(supplies, (0.02, 0.02), 0.0, load_ohm=100.0, mode=3.3, pr1=select, held=(rail, 0.0),
                      kind=kind, duration_s=62e-6, step_s=5e-6, solver={"method": "gear", "reltol": 1e-5})
    wave = solve(circuit)
    current = wave.currents[path - 1]
    assert not any(wave.currents[2 - path])
    at_turn_on = before if offset_ns == 100 else after
    if at_turn_on < 1.0:
        assert max(map(abs, current)) == 0
    else:
        first = next(i for i, amps in enumerate(current) if amps > 0)
        assert all(amps > 0 for amps in current[first:])
        assert wave.time[first] <= 50.01e-6 + 1.01 * 6.2e-6
        assert current[-1] == pytest.approx((3.3 - after) / (0.02 + 0.04), rel=1e-5)


@pytest.mark.parametrize("kind", ["power_mux", "tps2116"])
@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("path", [1, 2])
def test_deselect_during_the_cold_lead_never_passes_a_warm_pulse(kind, method, path):
    """The rail rises during the lead. Only the next path may make a fresh choice."""
    high = 2.0 if path == 2 else 0.0
    low = 2.0 - high
    select = ((0.0, high), (50e-6, high), (50.01e-6, low), (100e-6, low),
              (100.01e-6, high), (150e-6, high), (150.01e-6, low))
    rail = ((0.0, 0.99), (10e-6, 0.99), (10.002e-6, 1.01), (20e-6, 1.01), (20.002e-6, 0.99),
            (80e-6, 0.99), (80.002e-6, 1.01), (130e-6, 1.01), (130.002e-6, 0.99))
    circuit = Circuit((3.3, 3.3), (0.02, 0.02), 0.0, load_ohm=100.0, mode=3.3, pr1=select, held=(rail, 0.0),
                      kind=kind, duration_s=1.8e-3, step_s=5e-6, solver={"method": method, "reltol": 1e-5})
    wave = solve(circuit)
    outgoing, incoming = wave.currents[path - 1], wave.currents[2 - path]
    assert max(abs(amps) for t, amps in zip(wave.time, outgoing, strict=True) if 50e-6 < t < 150e-6) == 0
    assert max(abs((3.3 - pin) / 0.02) for t, pin in zip(wave.time, wave.inputs[path - 1], strict=True)
               if 50e-6 < t < 150e-6) < 1e-9
    assert max(amps for t, amps in zip(wave.time, incoming, strict=True) if 110e-6 < t < 130e-6) == pytest.approx((3.3 - 1.01) / 0.06)
    assert all(a == 0 or b == 0 for a, b in zip(outgoing, incoming, strict=True))


@pytest.mark.parametrize("kind", ["power_mux", "tps2116"])
@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("path", [1, 2])
def test_ripple_at_restart_voltage_does_not_reopen_a_settled_choice(kind, method, path):
    supply = (1.7, 0.0) if path == 1 else (0.0, 1.7)
    circuit = Circuit(supply, (0.01, 0.01), 0.0, load_ohm=100.0, pr1=2.0 if path == 1 else 0.0,
                      mode=3.3, kind=kind, held=(1.0, 0.0), declared={"on_resistance": 0.8},
                      duration_s=5e-7, step_s=2.5e-10, solver={"method": method, "reltol": 1e-5})
    design = circuit.design()
    bench = design["simulation_spec"]["testbenches"][0]
    held = next(source for source in bench["sources"] if source["id"] == "held")
    held.update(kind="sine", frequency_hz=2e8, amplitude=0.0005)
    wave = service.solve(design, {}).wave
    traces = {trace["name"]: trace["values"] for trace in wave["traces"]}
    output = traces["out"]
    assert min(output) < 0.9996 and max(output) > 1.0004
    expected = [(1.7 - volts) / 0.81 for volts in output]
    assert traces["primary" if path == 1 else "secondary"] == pytest.approx(expected)
    assert [(1.7 - volts) / 0.01 for volts in traces[f"in{path}"]] == pytest.approx(expected)


@pytest.mark.parametrize("method", ["trap", "gear"])
def test_only_ripple_during_restart_sampling_makes_the_choice_uncertain(method):
    """Move the same 200 MHz burst from before sampling to the second half of the 6.2 µs gap."""
    select = ((0.0, 0.0), (10e-9, 0.0), (10.01e-9, 2.0))
    circuit = Circuit((3.3, 0.0), (0.02, 0.02), 0.0, load_ohm=100.0, pr1=select, mode=3.3,
                      duration_s=6.6e-6, step_s=0.5e-9, solver={"method": method, "reltol": 1e-5})

    def burst(start):
        low, high = 0.9995, 1.0005
        rail = ((0.0, low), (start, low), *((start + n * 2.5e-9, high if n % 2 else low) for n in range(1, 81)))
        return replace(circuit, held=(rail, 0.0))

    early = solve(burst(1e-6))
    assert min(early.out) < 1 < max(early.out)
    assert not any(early.currents[0]) and not any(early.currents[1])
    with pytest.raises(ValueError, match="UNDECIDED: U1: the output keeps crossing"):
        solve(burst(4e-6))
