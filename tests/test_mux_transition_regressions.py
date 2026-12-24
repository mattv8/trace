"""Independent checks on external mux waveforms during a transition."""

import random
import shutil
from bisect import bisect_left
from collections.abc import Iterator
from dataclasses import dataclass, replace

import pytest
from mux_campaign import (
    OPEN_A,
    Circuit,
    Selection,
    Wave,
    at,
    counts_high,
    physics,
    random_storm,
    rule_at_every_sample,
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


def eligible_cutoffs_after_short_pulses(circuit: Circuit, wave: Wave, source: int) -> Iterator[float]:
    current = wave.currents[source]
    pin = wave.inputs[source]
    delay = circuit.parameters["switchover_delay"]
    release = circuit.parameters["reverse_release"]
    onset = None
    peak = 0.0
    for index, ampere in enumerate(current):
        if ampere > 0.0:
            if onset is None:
                onset = index
            peak = max(peak, ampere)
            continue
        if onset is not None and onset > 0 and ampere == 0.0 and peak > OPEN_A:
            # Bracket a complete forward pulse, not current already flowing at
            # the first sample or a gap first enabled after the cutoff.
            pulse_upper_s = wave.time[index] - wave.time[onset - 1]
            if pulse_upper_s < delay and wave.out[index] - pin[index] <= release - slack(release):
                yield wave.time[index]
        onset, peak = None, 0.0


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize(("seed", "source"), [
    pytest.param(600365, 0, id="IN1"),
    pytest.param(607295, 1, id="IN2"),
])
@pytest.mark.parametrize("refined", [False, True], ids=["original", "finer"])
def test_a_reacquired_warm_path_neither_inherits_nor_extends_the_delay(seed, source, refined):
    circuit = random_storm(random.Random(f"storms {seed}"))
    if refined:
        circuit = finer(circuit)
    wave = solve(circuit)

    assert not [*physics(circuit, wave), *rule_at_every_sample(circuit, wave)]
    assert not any(abs(first) > OPEN_A and abs(second) > OPEN_A
                   for first, second in zip(*wave.currents, strict=True))

    delay = circuit.parameters["switchover_delay"]
    measured = list(warm_gaps(circuit, wave))
    resolved = [gap for gap in measured if gap.verdict(delay) != "unavailable"]
    cutoffs = set(eligible_cutoffs_after_short_pulses(circuit, wave, source))
    reacquisitions = [gap for gap in measured if gap.source == source and gap.starts_s in cutoffs]
    assert any(gap.verdict(delay) != "unavailable" for gap in reacquisitions), (
        f"IN{source + 1}: no resolved same-path warm gap immediately after a forward pulse; "
        f"{len(cutoffs)} eligible cutoffs, {len(reacquisitions)} observed gaps"
    )
    early = [gap for gap in resolved if gap.longest_s is not None and gap.longest_s < delay]
    late = [gap for gap in resolved if gap.shortest_s > 1.01 * delay]
    unavailable = len(measured) - len(resolved)
    assert not (early or late), f"declared delay {delay:g} s; early: {early}; late: {late}; unavailable: {unavailable}"


@dataclass(frozen=True)
class WarmDeadline:
    source: int
    starts_s: float
    observed_until_s: float
    verdict: str
    end: str


def warm_deadlines(circuit: Circuit, wave: Wave) -> Iterator[WarmDeadline]:
    """Track open warm intervals even if the selected path never supplies current."""
    p = circuit.parameters
    delay = p["switchover_delay"]
    restart = p["restart_voltage"]
    release, blocking = p["reverse_release"], p["reverse_blocking"]
    cold_time = 1.02 * delay + 1.1 * (p["startup_delay"] + 1.5 * p["startup_rise"])
    compares = counts_high(True, at(circuit.mode, 0), p["mode_low"], p["mode_high"]) is False
    selection = Selection(p, bool(compares and wave.currents[1][0]))
    # Preserve the historical oracle's conservative cold-start exclusion.
    warm_from = cold_time if "OUT" in (circuit.initial_v or {}) else float("-inf")
    starts = [None, None]
    starts_after = [None, None]
    previous_time = None

    for index, time in enumerate(wave.time):
        out = wave.out[index]
        inputs = tuple(pin[index] for pin in wave.inputs)
        currents = tuple(path[index] for path in wave.currents)
        wanted = selection.follow(inputs, wave.mode[index], wave.pr1[index])
        if out <= restart + slack(restart):
            warm_from = time + cold_time
        for source, start in enumerate(starts):
            reverse_limit = release if start is None else blocking
            # Conduction itself can sag the source and change the sampled selection.
            if currents[source] > 0.0 and currents[1 - source] == 0.0 and time > warm_from:
                end = "forward current"
            elif any(currents):
                end = "other conduction"
            elif time <= warm_from:
                end = "cold or restart uncertain"
            elif wanted[source] is not True:
                end = "selection lost or uncertain"
            elif out - inputs[source] > reverse_limit - slack(reverse_limit):
                end = "reverse eligibility uncertain"
            elif inputs[source] - out <= slack(out):
                end = "source and output too close to require measurable current"
            elif circuit.held or circuit.taken(out, time) <= OPEN_A:
                end = "no provable load demand on the path"
            else:
                if start is None:
                    starts[source], starts_after[source] = time, previous_time
                continue

            if start is not None:
                yield _bracket_deadline(source, start, starts_after[source], previous_time, time, delay, end)
                starts[source] = None
        previous_time = time

    for source, start in enumerate(starts):
        if start is not None:
            yield _bracket_deadline(source, start, starts_after[source], previous_time, previous_time, delay, "wave ended")


def _bracket_deadline(source, start, starts_after, last_open, end_time, delay, end) -> WarmDeadline:
    upper = 1.01 * delay
    if last_open - start > upper:
        verdict = "late"
    elif end == "forward current" and starts_after is not None and end_time - starts_after <= upper:
        verdict = "within deadline"
    else:
        verdict = "unavailable"
    return WarmDeadline(source, start, last_open, verdict, end)


@pytest.fixture(scope="module", params=[
    pytest.param((600392, 0, 50.226773), id="IN1-nonclosing"),
    pytest.param((601199, 0, 59.630954), id="IN1-late-to-cold"),
    pytest.param((603238, 1, 163.402864), id="IN2-nonclosing"),
])
def warm_deadline_case(request):
    seed, source, cutoff_us = request.param
    circuit = random_storm(random.Random(f"storms {seed}"))
    return circuit, solve(circuit), source, cutoff_us * 1e-6


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_a_warm_path_starts_feeding_by_its_deadline(warm_deadline_case):
    circuit, wave, source, cutoff = warm_deadline_case
    delay = circuit.parameters["switchover_delay"]
    deadlines = [event for event in warm_deadlines(circuit, wave)
                 if event.source == source and abs(event.starts_s - cutoff) < delay / 10]
    assert len(deadlines) == 1, f"expected the warm interval following IN{source + 1} cutoff: {deadlines}"
    historical = list(rule_at_every_sample(circuit, wave))
    assert deadlines[0].verdict == "within deadline" and not historical, (deadlines[0], historical)


def target_warm_gap(circuit: Circuit, wave: Wave, source: int, cutoff: float) -> WarmGap:
    delay = circuit.parameters["switchover_delay"]
    target = [gap for gap in warm_gaps(circuit, wave)
              if gap.source == source and abs(gap.starts_s - cutoff) < delay / 10]
    assert len(target) == 1, f"expected one observed IN{source + 1} re-engagement near {cutoff:g} s: {target}"
    return target[0]


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_a_warm_path_has_a_resolved_gap_in_the_original_or_finer_wave(warm_deadline_case, record_property):
    circuit, wave, source, cutoff = warm_deadline_case
    delay = circuit.parameters["switchover_delay"]
    original = target_warm_gap(circuit, wave, source, cutoff)
    verdict = original.verdict(delay)
    record_property("original_warm_gap", f"{verdict}: {original}")
    assert verdict != "violation", (original, delay, verdict)
    if verdict == "unavailable":
        refined_circuit = finer(circuit)
        refined = target_warm_gap(refined_circuit, solve(refined_circuit), source, cutoff)
        refined_verdict = refined.verdict(delay)
        record_property("refined_warm_gap", f"{refined_verdict}: {refined}")
        assert refined_verdict == "within bound", (original, verdict, refined, refined_verdict, delay)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("method", ["trap", "gear"])
def test_brief_priority_cancellation_requires_a_fresh_full_delay(method):
    delay = 10e-3
    reverse_response = 10e-9
    first_request = delay / 4
    cancel = first_request + 0.99 * delay
    retry = cancel + 125e-12
    edge = 5e-12
    priority = ((0.0, 0.0), (first_request, 0.0), (first_request + edge, 2.0),
                (cancel, 2.0), (cancel + edge, 0.0), (retry, 0.0), (retry + edge, 2.0))
    circuit = Circuit((3.3, 0.0), (0.0, 0.0), 0.0, load_ohm=100.0, mode=3.3, pr1=priority,
                      held=(2.0, 0.0), duration_s=retry + 1.1 * delay, step_s=delay / 3,
                      declared={"switchover_delay": delay, "reverse_response": reverse_response},
                      solver={"method": method})
    wave = solve(circuit)

    high = circuit.parameters["priority_reference"]
    low = high - circuit.parameters["priority_hysteresis"]
    assert wave.pr1[0] < low and min(wave.mode) > circuit.parameters["mode_high"]
    requests = []
    selected = False
    last_known = wave.time[0]
    for time, signal in zip(wave.time, wave.pr1, strict=True):
        state = counts_high(selected, signal, low, high)
        if state is None:
            continue
        if state != selected:
            requests.append((state, last_known, time))
            selected = state
        last_known = time
    assert [state for state, _, _ in requests] == [True, False, True]
    _, earliest_request, latest_request = requests[-1]

    assert min(wave.out) > circuit.parameters["restart_voltage"]
    assert all(pin > out for pin, out in zip(wave.inputs[0], wave.out, strict=True))
    assert not any(wave.currents[1])
    first_current = next((i for i, ampere in enumerate(wave.currents[0]) if ampere != 0.0), None)
    assert first_current is not None and first_current > 0
    assert all(ampere > 0.0 for ampere in wave.currents[0][first_current:])
    assert wave.time[first_current - 1] >= latest_request
    gap = WarmGap(0, latest_request, wave.time[first_current - 1] - latest_request,
                  wave.time[first_current] - earliest_request)
    historical = list(rule_at_every_sample(circuit, wave))
    assert gap.verdict(delay) == "within bound" and not historical, (gap, gap.verdict(delay), historical)


def reverse_cancellation(method: str) -> Circuit:
    delay = 8e-3
    request = 1.5e-3
    reverse = request + 0.73 * delay
    release = reverse + 170e-12
    edge = 5e-12
    held = ((0.0, 2.0), (reverse, 2.0), (reverse + edge, 3.5), (release, 3.5), (release + edge, 2.0))
    return Circuit((3.3, 0.0), (0.0, 0.0), 0.0, mode=3.3, load_ohm=100.0,
                   pr1=((0.0, 0.0), (request, 0.0), (request + edge, 2.0)),
                   held=(held, 0.0), duration_s=release + 1.1 * delay, step_s=delay / 3,
                   declared={"switchover_delay": delay, "reverse_response": 10e-9,
                             "startup_delay": 1e-4 + 100e-12, "startup_rise": 8e-4},
                   solver={"method": method})


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
@pytest.mark.parametrize("method", ["trap", "gear"])
def test_reverse_blocking_cancels_pending_warm_engagement(method):
    circuit = reverse_cancellation(method)
    wave = solve(circuit)
    p = circuit.parameters
    # The ideal clamp's falling edge crosses the release voltage at a known time.
    # Use the release threshold rather than the edge start or raw IN1 equality.
    points, _ = circuit.held
    (fall, high), (end, low) = points[-2:]
    release_v = circuit.input_levels[0] + p["reverse_release"]
    origin = fall + (end - fall) * (high - release_v) / (high - low)
    release_sample = bisect_left(wave.time, origin)
    assert 0 < release_sample < len(wave.time)
    before = release_sample - 1
    assert wave.out[before] - wave.inputs[0][before] > p["reverse_release"]
    assert wave.out[release_sample] - wave.inputs[0][release_sample] <= p["reverse_release"]
    assert max(wave.out) - circuit.input_levels[0] > p["reverse_blocking"]
    assert min(wave.out) > p["restart_voltage"] and min(wave.inputs[0]) > p["uvlo"]
    assert min(wave.mode) > p["mode_high"]

    current = wave.currents[0]
    first = next((index for index, value in enumerate(current) if value != 0.0), None)
    assert first is not None and first > release_sample
    assert not any(wave.currents[1])
    assert all(value > 0.0 for value in current[first:])
    assert min(wave.pr1[before:first + 1]) > p["priority_reference"]
    assert all(out - pin <= p["reverse_release"]
               for out, pin in zip(wave.out[release_sample:first + 1],
                                   wave.inputs[0][release_sample:first + 1], strict=True))
    delay = p["switchover_delay"]
    gap = WarmGap(0, origin, wave.time[first - 1] - origin, wave.time[first] - origin)
    assert gap.verdict(delay) == "within bound", (gap, delay, gap.verdict(delay))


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
