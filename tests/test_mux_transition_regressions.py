"""Independent checks on external mux waveforms during a transition."""

import random
import shutil
from collections.abc import Iterator
from dataclasses import dataclass, replace

import pytest
from mux_campaign import (
    Circuit,
    Selection,
    Wave,
    counts_high,
    random_storm,
    slack,
    solve,
)


@dataclass(frozen=True)
class WarmGap:
    source: int
    starts_s: float
    shortest_s: float
    longest_s: float | None

    def verdict(self, delay_s: float) -> str:
        if self.shortest_s > 1.01 * delay_s:
            return "violation"
        if self.longest_s is not None:
            if self.longest_s < delay_s:
                return "violation"
            if delay_s <= self.shortest_s and self.longest_s <= 1.01 * delay_s:
                return "within bound"
        return "unavailable"


@dataclass
class OpenPath:
    last_ineligible: float | None = None
    first_eligible: float | None = None

    def observe(self, time: float, eligible: bool | None) -> None:
        if eligible is False:
            self.last_ineligible = time
        if eligible is not True:
            self.first_eligible = None
        elif self.first_eligible is None:
            self.first_eligible = time

    def closes(self, source: int, before: float, now: float) -> WarmGap | None:
        if self.last_ineligible == before:
            return None
        latest = self.first_eligible
        earliest = self.last_ineligible
        if latest is None:
            return WarmGap(source, before, 0.0, None)
        return WarmGap(source, latest, before - latest, now - earliest if earliest is not None else None)


def warm_gaps(circuit: Circuit, wave: Wave) -> Iterator[WarmGap]:
    """Bracket each observed warm engagement from the samples, without adding gate time."""
    parameters = circuit.parameters
    restart = parameters["restart_voltage"]
    release = parameters["reverse_release"]
    blocking = parameters["reverse_blocking"]
    compares = counts_high(True, wave.mode[0], parameters["mode_low"], parameters["mode_high"]) is False
    selection = Selection(parameters, bool(compares and wave.currents[1][0]))
    starts_in_progress = "OUT" in (circuit.initial_v or {})
    paths = (OpenPath(), OpenPath())
    for index, time in enumerate(wave.time):
        inputs = tuple(values[index] for values in wave.inputs)
        wanted = selection.follow(inputs, wave.mode[index], wave.pr1[index])
        conducting = tuple(values[index] != 0.0 for values in wave.currents)
        out = wave.out[index]
        for source, path in enumerate(paths):
            observed_start = path.last_ineligible is not None or not starts_in_progress
            if observed_start and conducting[source] and index and not wave.currents[source][index - 1] and (
                gap := path.closes(source, wave.time[index - 1], time)
            ):
                yield gap
            drop = out - inputs[source]
            if any(conducting) or wanted[source] is False or out < restart - slack(restart):
                eligible = False
            elif wanted[source] is None or out <= restart + slack(restart):
                eligible = None
            elif drop <= release - slack(release):
                eligible = True
            elif drop >= blocking + slack(blocking):
                eligible = False
            else:
                eligible = True if path.first_eligible is not None and drop < blocking - slack(blocking) else None
            path.observe(time, eligible)


def finer(circuit: Circuit) -> Circuit:
    return replace(circuit, solver=circuit.solver | {
        "method": "gear", "reltol": 1e-5, "max_step_s": circuit.step_s / 20,
    })


@pytest.mark.parametrize(("shortest", "longest", "expected"), [
    (0.99, 0.999, "violation"),
    (1.011, 1.02, "violation"),
    (1.0, 1.01, "within bound"),
    (0.99, 1.005, "unavailable"),
    (1.005, 1.02, "unavailable"),
    (0.0, None, "unavailable"),
])
def test_sample_uncertainty_does_not_change_the_one_percent_limit(shortest, longest, expected):
    assert WarmGap(1, 0.0, shortest, longest).verdict(1.0) == expected


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("storage_scale", [0.99, 1.0, 1.01])
def test_each_measurable_warm_reengagement_has_the_declared_gap(storage_scale):
    storm = random_storm(random.Random("storms 407749"))
    circuit = replace(finer(storm), farad=storm.farad * storage_scale)
    delay = circuit.parameters["switchover_delay"]
    gaps = list(warm_gaps(circuit, solve(circuit)))
    assert any(gap.source == 1 and gap.verdict(delay) == "within bound" for gap in gaps)
    assert not [gap for gap in gaps if gap.verdict(delay) == "violation"]


def clamped_restart(fall_lead_ns: int) -> Circuit:
    storm = random_storm(random.Random("storms 405353"))
    # Force OUT across restart at a known time, rather than letting the solver's
    # error in the capacitor discharge decide whether a cold start occurs.
    fall = 96.2e-6 - fall_lead_ns * 1e-9
    clamp = ((0.0, 3.12), (82e-6, 3.12), (84e-6, 1.2), (fall, 1.2), (fall + 1e-9, 0.8))
    circuit = finer(storm)
    return replace(circuit, held=(clamp, 1e-4), solver=circuit.solver | {"max_step_s": 25e-9})


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("fall_lead_ns", [100, 4, 2, 1, 0, -2])
def test_cold_handover_waits_for_the_ramp_without_impossible_backflow(fall_lead_ns):
    circuit = clamped_restart(fall_lead_ns)
    wave = solve(circuit)
    p = circuit.parameters
    source_v = circuit.input_levels[0]
    current = [(source_v - pin) / circuit.ohm[0] for pin in wave.inputs[0]]
    opened = next(index for index, amps in enumerate(wave.currents[1]) if amps == 0.0)
    forward = next(index for index in range(opened, len(current)) if current[index] > 1e-6)
    impossible_current = min((amps for amps, pin, out in zip(current, wave.inputs[0], wave.out, strict=True)
                              if pin > out), default=0.0)

    if wave.out[forward] >= p["restart_voltage"]:
        assert fall_lead_ns != 100, "the early clamp must force a cold start"
        assert impossible_current >= -1e-6
        return
    # With the clamp below restart but above 10% of IN1, forward current starts
    # only after the turn-on delay and the corresponding part of the 10–90% slew.
    fraction = (wave.out[forward] + current[forward] * p["on_resistance"]) / wave.inputs[0][forward]
    assert 0.1 < fraction < 0.9
    startup = p["startup_delay"] + (fraction - 0.1) * p["startup_rise"] / 0.8
    shortest = wave.time[forward - 1] - wave.time[opened]
    longest = wave.time[forward] - wave.time[opened - 1]
    earliest = p["switchover_delay"] + 0.95 * startup
    latest = 1.01 * p["switchover_delay"] + 1.05 * startup
    assert impossible_current >= -1e-6 and earliest <= shortest <= longest <= latest, (
        f"IN1 reverse current {impossible_current:g} A; forward gap [{shortest * 1e6:.4f}, {longest * 1e6:.4f}] µs, "
        f"expected [{earliest * 1e6:.4f}, {latest * 1e6:.4f}] µs"
    )


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_a_held_output_can_drive_real_backflow_through_the_input_resistor():
    circuit = Circuit((3.3, 0.0), (1e-3, 1.0), 47e-6, load_ohm=100.0, mode=3.3, pr1=3.3,
                      duration_s=5e-4, step_s=1e-5, initial_v={"OUT": 3.31})
    wave = solve(circuit)
    index = max(range(len(wave.time)), key=wave.inputs[0].__getitem__)
    pin, out = wave.inputs[0][index], wave.out[index]
    assert out > pin
    assert -0.25 < (3.3 - pin) / circuit.ohm[0] < -0.15
