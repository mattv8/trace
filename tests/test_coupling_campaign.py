"""Can a valid chip contradict a closed result? Random circuits, firmware and chips against an independent oracle.

Every case draws a circuit and a firmware, verifies the loop with the real engine, and then simulates chips that the
declaration allows, event by event. The engine sees every net up to half the tolerance early or late, as a solver might
show it. Set TRACE_COUPLING_CASES for a longer campaign than the default.

A chip that contradicts a closed result is one of three kinds. It noticed its events in an order that none of the
completed loops has: the engine claims that there is no such chip. It noticed them in a known order at other times: there
the engine only takes a sample. Or it ran below its range and the verdict did not say so.
"""

import math
import os
from collections import Counter
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import groupby, pairwise, product
from random import Random

import pytest
from coupling_fixtures import ExactCircuit, ScriptedGuest, coupling
from coupling_oracle import (
    VDD,
    Apart,
    Beat,
    Chip,
    Count,
    Firmware,
    First,
    Follower,
    Inverse,
    Line,
    Look,
    Pulse,
    Toggle,
    Truth,
    Unknown,
    World,
)

from tracecad.sim.firmware import distances
from tracecad.sim.firmware.chip import ChipBoundary
from tracecad.sim.firmware.corner import Loops, Setup, verdicts
from tracecad.sim.firmware.esp32_lab import lab_script
from tracecad.sim.firmware.history import PadChange
from tracecad.sim.firmware.outcomes import Outcomes
from tracecad.sim.firmware.variants import Pair
from tracecad.sim.firmware.verify import Verification

CASES = int(os.environ.get("TRACE_COUPLING_CASES", "24"))
CHIPS = 40
US, TOLERANCE, HORIZON = 1e-6, 1.0, 500.0
FAST = 2e-4
A, B, C = "gpio34", "gpio35", "gpio36"
WIDE, NARROW, EXACT = (0.25, 0.75), (0.4, 0.6), (0.5, 0.5)
STEADY: Line = [(0.0, VDD), (HORIZON + 1, VDD)]
ACCEPTED = {"longest_s": 1e-3, "reason": "campaign"}


# What a board can ask for

@dataclass(frozen=True)
class EndsHigh:
    """A pad is high at the end, or a little earlier."""

    gpio: int
    least: float = 0.0

    def holds(self, highs: dict[int, list[tuple[float, float]]]) -> bool:
        return any(start <= HORIZON - self.least <= end for start, end in highs[self.gpio])


@dataclass(frozen=True)
class Held:
    """A pad is high for at least this long without a break."""

    gpio: int
    least: float

    def holds(self, highs):
        return any(end - start >= self.least for start, end in highs[self.gpio])


@dataclass(frozen=True)
class Together:
    """Two pads are high at once for at least this long."""

    one: int
    other: int
    least: float

    def holds(self, highs):
        return any(min(b, d) - max(a, c) >= self.least for a, b in highs[self.one] for c, d in highs[self.other])


def moved(requirements, draw: Random) -> tuple:
    """The same requirements with their times off by up to twice the tolerance."""
    return tuple(replace(item, least=max(item.least + draw.uniform(-2, 2) * TOLERANCE, 0.0)) for item in requirements)


def judged(pads: dict[int, list[tuple[float, str]]], requirements) -> tuple[bool, ...]:
    highs = {}
    for gpio, states in pads.items():
        ends = [time for time, _ in states[1:]] + [HORIZON]
        highs[gpio] = [(time, end) for (time, level), end in zip(states, ends, strict=True) if level == "1"]
    return tuple(requirement.holds(highs) for requirement in requirements)


# Random circuits

def rails(draw: Random, moments, start: float = 0.0, width: float | None = None) -> Line:
    """A net that goes from one rail to the other at each of these times."""
    line, level = [(0.0, start)], start
    for moment in sorted(moments):
        wide = draw.choice([FAST, FAST, 0.5, 10.0, 40.0]) if width is None else width
        begin = max(moment - wide / 2, line[-1][0] + 1e-4)
        line += [(begin, level), (begin + wide, VDD - level)]
        level = VDD - level
    return [*line, (max(HORIZON, line[-1][0]) + 1, level)]


def near(draw: Random, moment: float) -> float:
    """A time that the solver cannot, or can only just, tell from another one."""
    return moment + draw.choice([0.0, 0.0, 1e-3, -1e-3, draw.uniform(-3, 3), draw.uniform(-3, 3), draw.uniform(-30, 30)])


def ramps(draw: Random) -> dict:
    """Several inputs on one slow ramp, or on similar ones, or with an edge of their own beside or inside it."""
    begin, wide = draw.uniform(60, 150), draw.uniform(20, 150)
    slope = [(0.0, 0.0), (begin, 0.0), (begin + wide, VDD), (HORIZON + 1, VDD)]
    similar = [slope[0], *((time + draw.uniform(-9, 9), volts) for time, volts in slope[1:3]), slope[3]]
    inside, elsewhere = (rails(draw, [near(draw, moment)]) for moment in (begin + wide / 2, begin + wide + 100))
    return {"inputs": {A: slope, B: draw.choice([slope, slope, similar, inside]), C: draw.choice([slope, inside, elsewhere, elsewhere])},
            "bands": dict.fromkeys((A, B, C), WIDE), "rules": (First, Apart, Look, Count)}


def crossings(draw: Random) -> dict:
    """Edges that nearly coincide, most of them in pairs, and some with the end of the run."""
    moments = [draw.uniform(60, 420) for _ in range(draw.randint(1, 3))] + [HORIZON] * (draw.random() < 0.3)
    edges = {channel: [] for channel in (A, B, C)}
    for moment in moments:
        for channel in draw.sample((A, B, C), draw.choice([1, 2, 2, 2, 3])):
            edges[channel].append(near(draw, moment))
    return {"inputs": {channel: rails(draw, [time for time in times if time < HORIZON + 0.9], width=FAST) for channel, times in edges.items()},
            "bands": dict.fromkeys((A, B, C), EXACT), "rules": (First, Look, Toggle, Apart)}


def starts(draw: Random) -> dict:
    """Power and enable switch the chip at about the same time, and inputs change with them."""
    first, fall, rise = draw.uniform(20, 60), draw.uniform(200, 260), draw.uniform(300, 360)
    widths = [draw.choice([FAST, 0.5, 5.0]) for _ in range(2)]
    supply, enable, operating_v = STEADY, rails(draw, [first, fall, rise], width=widths[0]), (3.0, 3.6)
    kind = draw.choice(["enable", "loss", "swap"])
    if kind == "loss":
        supply = rails(draw, [first, fall, rise], width=widths[1])
        enable = rails(draw, [first + 20, near(draw, fall), rise + 20], width=widths[0])
    elif kind == "swap":  # The enable falls through its level just as the supply reaches 2 V: the chip may never start.
        supply, operating_v = rails(draw, [first], width=widths[1]), (2.0, 3.6)
        meet = first - widths[1] / 2 + widths[1] * 2.0 / VDD + draw.choice([0.0, 0.0, FAST, -FAST, draw.uniform(-3, 3)])
        begin = meet - widths[0] * (VDD - NARROW[0] * 2.0) / VDD
        enable = [(0.0, VDD), (begin, VDD), (begin + widths[0], 0.0), (rise, 0.0), (rise + 0.5, VDD), (HORIZON + 1, VDD)]
    inputs = {channel: rails(draw, [near(draw, draw.choice([first, fall, rise, draw.uniform(80, 420)])) for _ in range(draw.randint(0, 2))])
              for channel in (A, B)}
    return {"supply": supply, "enable": enable, "operating_v": operating_v, "inputs": inputs,
            "bands": {A: draw.choice([WIDE, NARROW, EXACT]), B: NARROW, "enable": NARROW}, "minimum_low": draw.choice([0.0, 0.0, 5.0]),
            "exact": draw.random() < 0.5, "rules": (First, Look, Count, Pulse, Toggle, Beat, Beat)}


def spikes(draw: Random) -> dict:
    """Pulses that a solver with long steps does not see."""
    line, time, widths = [(0.0, 0.0)], 40.0, []
    for _ in range(draw.randint(1, 3)):
        time += draw.uniform(30, 120)
        half = draw.uniform(3, 12)
        widths.append(half / 2)
        line += [(time, 0.0), (time + half, VDD), (time + 1.5 * half, VDD), (time + 2.5 * half, 0.0)]
        time += 3 * half
    return {"inputs": {A: [*line, (HORIZON + 1, 0.0)], B: rails(draw, [draw.uniform(200, 300)], width=250.0)},
            "bands": dict.fromkeys((A, B), EXACT), "shortest": min(widths), "samples": draw.choice([8, 10, 20, 40, 80, 160, 320]),
            "corners": False, "rules": (Count, Toggle, First)}


def bounces(draw: Random) -> dict:
    """A bouncing contact behind a filter. In half of the cases some turns of the net lie between its guaranteed levels."""
    line, time = [(0.0, 0.0)], draw.uniform(40, 80)
    line.append((time, 0.0))
    tops, bottoms = ((24, 30), (0, 6)) if draw.random() < 0.5 else ((6, 30), (0, 15))
    for _ in range(draw.randint(1, 4)):
        for step in (draw.randint(*tops), draw.choice([0, 0, draw.randint(*bottoms)])):
            time += draw.uniform(10, 40)
            line.append((time, step * VDD / 30))
    line.append((time + draw.uniform(10, 40), draw.choice([0.0, VDD])))
    return {"inputs": {A: [*line, (HORIZON + 1, line[-1][1])], B: rails(draw, [draw.uniform(60, 400)])},
            "bands": {A: WIDE, B: NARROW}, "rules": (Count, Toggle, First, Pulse)}


def feedback(draw: Random) -> dict:
    """What the firmware drives comes back to it."""
    other = draw.choice([Follower(18, draw.uniform(0.02, 2.0), 0.0), rails(draw, [draw.uniform(60, 400), draw.uniform(60, 400)])])
    return {"inputs": {A: Follower(18, draw.uniform(0.02, 2.0), draw.choice([0.0, VDD]), draw.random() < 0.5), B: other},
            "bands": {A: draw.choice([NARROW, WIDE]), B: draw.choice([WIDE, NARROW, EXACT])}, "rules": (Inverse, Count, Apart, Toggle),
            "latencies": (5.0, 20.0, 40.0)}


def unknown_pads(draw: Random) -> dict:
    """Pads that nobody can state for a while drive nets that the firmware reads, some of them too slow to notice it."""
    rates = [3.0 * 10 ** draw.uniform(-3, 0) for _ in range(2)]
    return {"inputs": {A: Follower(18, rates[0], 0.0), B: Follower(19, rates[1], 0.0)},
            "bands": {A: NARROW, B: draw.choice([EXACT, NARROW])}, "rules": (First, Look, Count, Apart),
            "others": (Unknown,) * draw.randint(1, 2)}


FAMILIES = (ramps, crossings, starts, spikes, bounces, feedback, unknown_pads)
SEED_IDS = {ramps: "ramps", crossings: "crossings", starts: "starts", spikes: "spikes",
            bounces: "bounces", feedback: "feedback", unknown_pads: "unknown_pads"}


# One case, for the engine and for the oracle

@dataclass(frozen=True)
class Case:
    world: World
    firmware: Firmware
    requirements: tuple
    shortest: float
    sampling: dict
    skew: dict[str, float]


def draw_case(family, number: int) -> Case:
    draw = Random(f"{SEED_IDS[family]}-{number}")
    drawn = family(draw)
    world = World(HORIZON, drawn.get("supply", STEADY), drawn.get("enable"), drawn["inputs"], drawn["bands"],
                  drawn.get("minimum_low", 0.0), drawn.get("operating_v", (3.0, 3.6)))

    latencies = drawn.get("latencies", (0.2, 0.2, 1.0, 5.0, 20.0))

    def rule(kind):
        a, b = draw.sample(list(world.inputs), 2)
        return kind, {"a": a, "b": b, "latency": draw.choice(latencies), "time": draw.uniform(8, 60), "count": draw.randint(1, 3)}

    kinds = [draw.choice(drawn["rules"]), *drawn.get("others", (draw.choice(drawn["rules"]),) * draw.randint(0, 1))]
    firmware = Firmware({gpio: rule(kind) for gpio, kind in zip((18, 19, 21), kinds, strict=False)})
    requirements = [EndsHigh(18), Held(18, draw.uniform(5, 40))]
    requirements += [Together(18, 19, draw.uniform(5, 20))] if 19 in firmware.rules else []
    skew = {name: 0.0 if drawn.get("exact") else draw.uniform(-0.5, 0.5) * TOLERANCE for name in ("supply", "enable", *world.inputs)}
    return Case(world, firmware, tuple(requirements), drawn.get("shortest", 2 * TOLERANCE),
                {"samples": drawn.get("samples", 200), "corners": drawn.get("corners", True)}, skew)


def declared(case: Case) -> dict:
    world = case.world

    def thresholds(channel):
        low, high = world.bands[channel]
        return {name: {"supply_fraction": share} for name, share in
                {"low": low, "falling": (low + high) / 2, "rising": (low + high) / 2, "high": high}.items()}

    pins = [{"gpio": int(channel.removeprefix("gpio")), "pad": channel, "input": thresholds(channel)} for channel in world.inputs]
    pins += [{"gpio": gpio, "pad": f"out{gpio}", "output": {"high_ohm": 30.0, "low_ohm": 20.0}, "unknown": ACCEPTED}
             for gpio in case.firmware.rules]
    enable = {} if world.enable is None else {"enable": {
        "pad": "8", "minimum_low_s": world.minimum_low * US, "thresholds": thresholds("enable")}}
    return coupling(pins=pins, tolerance_s=TOLERANCE * US, shortest_pulse_s=case.shortest * US, budget={"rounds": 256}, **enable,
                    supply={"pad": "3", "on_v": 2.0, "off_v": 1.8, "operating_v": list(world.operating_v), "settle_s": 0.0,
                            "below_range": ACCEPTED})


def followed(net: Follower, states: list[tuple[float, str]]) -> Line:
    """The polyline of a net that follows a pad with these states."""
    line, volts, since, target = [(0.0, net.rest)], net.rest, 0.0, net.rest
    for time, level in [*states, (HORIZON + 1, None)]:
        arrives = since + abs(target - volts) / net.rate
        if since < arrives < time:
            line.append((arrives, target))
        volts = target if arrives <= time else volts + math.copysign((time - since) * net.rate, target - volts)
        if time > line[-1][0]:
            line.append((time, volts))
        since, target = time, target if level is None else net.target(level)
    return line


def solved_lines(case: Case, share: float, drives: dict[int, list[tuple[float, str]]]) -> dict:
    """Every net in seconds, off by a share of its skew. A net cannot follow a pad before the pad has moved."""
    def seconds(line, shift):
        return [(time * US + (shift * share * US if index else 0.0), volts) for index, (time, volts) in enumerate(line)]

    states = {gpio: [(time / US, level) for time, level in changes] for gpio, changes in drives.items()}
    found = {"supply": seconds(case.world.supply, case.skew["supply"])}
    if case.world.enable is not None:
        found["enable"] = seconds(case.world.enable, case.skew["enable"])
    for channel, net in case.world.inputs.items():
        follows = isinstance(net, Follower)
        line, shift = (followed(net, states[net.source]), abs(case.skew[channel])) if follows else (net, case.skew[channel])
        found[int(channel.removeprefix("gpio"))] = seconds(line, shift)
    return found


def replayed(firmware: Firmware, inputs) -> list[PadChange]:
    """The firmware as the emulator runs it: from the lines of the script, in their order."""
    script = [line.split() for line in lab_script(inputs).splitlines()]
    on, levels, pads = ["E", "0", "0"] not in script, {}, []
    firmware.stop()

    def run_to(end_ns: float) -> None:
        while on and (time := firmware.next_time()) * 1000 < end_ns:
            pads.extend(PadChange(round(time * 1000), gpio, level, "N") for gpio, level in firmware.advance(time))

    for at_ns, lines in groupby(script, key=lambda words: int(words[1])):
        run_to(at_ns)
        boots = on and at_ns == 0
        for kind, _, *words in lines:
            if kind == "I":
                channel, value = f"gpio{words[0]}", int(words[1])
                if on and not boots and levels.get(channel, 0) != value:
                    firmware.edge(at_ns / 1000, channel, value)
                levels[channel] = value
            elif kind == "E" and at_ns:
                on = boots = words[0] == "1"
                if not on:
                    firmware.stop()
                    pads += [PadChange(at_ns, gpio, "Z", "N") for gpio in firmware.rules]
        if boots:
            firmware.boot(at_ns / 1000, levels)
    run_to(HORIZON * 1000)
    return pads


def noticed(inputs) -> tuple[tuple, ...]:
    """What a chip notices of an input history, in its order, as the oracle lists it. A start comes with what it finds."""
    found, levels, on, start_ns = [], {}, False, 0
    for at_ns, events in groupby(inputs, key=lambda event: event.at_ns):
        changes = {event.channel: event.value for event in events}
        enable = changes.pop("enable", None)
        starts = bool(enable) and not on
        if starts:
            on, start_ns = True, at_ns
        elif on:
            found += changes.items()
        levels |= changes
        if starts:
            found.append(("on", *sorted(levels.items())))
        elif on and enable == 0:
            on = False
            if found[-1][0] == "on" and at_ns - start_ns < Firmware.BOOT * 1000:
                found.pop()
            else:
                found.append(("off",))
    return tuple(found)


@dataclass(frozen=True)
class Verdict:
    """What the engine says about a case, and the order of events in every completed loop that it judged for that."""

    status: str
    expected: tuple[bool, ...] = ()
    orders: frozenset[tuple] = frozenset()
    assumes: bool = False


def verified(case: Case) -> Verdict:
    chip = declared(case)

    def checks(drives):
        pads = {gpio: [(time / US, level) for time, level in states] for gpio, states in drives.items()}
        return [{"id": str(index), "status": "pass" if holds else "fail"} for index, holds in enumerate(judged(pads, case.requirements))]

    def circuit_for(variant):
        lines = partial(solved_lines, case, 0.25 if variant.refined else 1.0)
        return ExactCircuit(chip, HORIZON * US, lines, variant, checks=checks, **case.sampling)

    try:
        verification = Verification(Setup(chip, ScriptedGuest(chip, partial(replayed, case.firmware)), circuit_for), HORIZON * US)
        if verification.nominal.unfinished:
            return Verdict("unfinished")
        verification.verify()
    except ValueError:
        return Verdict("failed")
    loops, closure = verification.loops, verification.nominal
    return Verdict(
        "inconclusive" if loops.reasons else "closed", tuple(status == "pass" for status in verdicts(closure)),
        frozenset(noticed(item.closure.inputs) for item in (loops.nominal, *loops.compared) if item.finished),
        bool(loops.assumed))


# Chips that the declaration allows

def valid_chips(case: Case, draw: Random):
    """First chips at the ends of every range, then any."""
    world = case.world
    bands = {channel: band for channel, band in world.bands.items() if channel in world.inputs or world.enable is not None}
    ends = [dict(zip(bands, pairs, strict=True)) for pairs in
            product(*([(low, low), (low, high), (high, high)] if low < high else [(low, high)] for low, high in bands.values()))]
    draw.shuffle(ends)

    def anywhere(low, high):
        one = draw.uniform(low, high)
        return tuple(sorted((one, draw.choice([one, draw.uniform(low, high), low, high]))))

    for number in range(CHIPS):
        levels = ends[number] if number < min(len(ends), CHIPS // 3) else {name: anywhere(*band) for name, band in bands.items()}
        yield Chip(levels, draw.randrange(10**9), draw.uniform(0, world.minimum_low))


def small_errors_explain(case: Case, chip: Chip, truth: Truth, expected: tuple[bool, ...], draw: Random) -> bool:
    """Whether the chip ends as the engine says once times are off by less than the tolerance.

    It must still see the same events in the same order, because an order has no tolerance. Only in a loop with many
    edges can the delays of its feedback add up and change even that. The engine reports how far such a loop drifts.
    """
    if len(truth.noticed) > 8:
        drifts = (Truth(case.world.moved(draw, TOLERANCE, nets=Follower), chip, case.firmware.moved(draw, TOLERANCE)) for _ in range(100))
        if any(judged(drift.pads, case.requirements) == expected for drift in drifts):
            return True
    for _ in range(300):
        other = Truth(case.world.moved(draw, TOLERANCE), chip, case.firmware.moved(draw, TOLERANCE))
        if truth.noticed == other.noticed and judged(other.pads, moved(case.requirements, draw)) == expected:
            return True
    return False


def contradiction(case: Case, verdict: Verdict) -> tuple[str, Chip] | None:
    """The first valid chip that ends otherwise than the engine says, and of which kind it is."""
    draw = Random(0)
    for chip in valid_chips(case, draw):
        truth = Truth(case.world, chip, case.firmware)
        if truth.shortest_pulse < case.shortest:  # Shorter than the declaration cares about, so outside of its claim.
            continue
        if truth.below_range and not verdict.assumes:
            return "unsaid", chip
        if judged(truth.pads, case.requirements) != verdict.expected and not small_errors_explain(case, chip, truth, verdict.expected, draw):
            return ("between" if tuple(truth.noticed) in verdict.orders else "unseen"), chip
    return None


@dataclass
class Tally:
    """How the cases of a campaign end, and the chips that contradict a closed one, by kind and number of the case."""

    statuses: Counter
    contradictions: dict[str, dict[int, Chip]]
    baseline_closed: set[int] = field(default_factory=set)


def campaign(family, cases: int) -> Tally:
    tally = Tally(Counter(), {"unseen": {}, "between": {}, "unsaid": {}})
    for number in range(cases):
        case = draw_case(family, number)
        verdict = verified(case)
        tally.statuses[verdict.status] += 1
        if number < 24 and verdict.status == "closed":
            tally.baseline_closed.add(number)
        if verdict.status == "closed" and (found := contradiction(case, verdict)):
            kind, chip = found
            tally.contradictions[kind][number] = chip
    return tally


@pytest.mark.parametrize("family", FAMILIES, ids=lambda family: family.__name__)
def test_no_valid_chip_contradicts_a_closed_result(family):
    tally = campaign(family, CASES)
    print(family.__name__, dict(tally.statuses), {kind: len(found) for kind, found in tally.contradictions.items()})
    assert not tally.contradictions["unseen"]
    assert not tally.contradictions["unsaid"]
    assert len(tally.contradictions["between"]) <= tally.statuses["closed"] / 50
    # An engine that never closes would pass, too.
    assert tally.statuses["closed"] >= CASES // 8
    if CASES >= 24:
        baseline = {
            "ramps": {1, 5, 6, 9, 13, 15, 16, 17, 21, 23},
            "crossings": {0, 1, 5, 7, 8, 10, 11, 12, 13, 14, 15, 16, 18, 21, 23},
            "starts": {0, 1, 2, 3, 5, 9, 11, 12, 13, 14, 16, 17, 18, 19, 20, 22, 23},
            "spikes": {3, 4, 5, 7, 9, 14, 15, 18, 20, 23},
            "bounces": {0, 3, 4, 5, 7, 9, 10, 11, 14, 15, 16, 18, 19, 22, 23},
            "feedback": {0, 1, 2, 3, 6, 7, 8, 11, 12, 13, 14, 16, 19, 20, 22, 23},
            "unknown_pads": {3, 4, 10, 11, 13, 14, 15, 16},
        }
        # These closed before events were matched by cause. A closed result may be gained, never lost.
        assert baseline[SEED_IDS[family]] <= tally.baseline_closed


# The campaign has teeth: without one safeguard of the engine it finds a chip that contradicts a closed result. Safeguards
# against what the oracle takes for a small error have fixed controls, at the end of test_coupling_soundness.py.

def without_assumptions(monkeypatch):
    """The verdict rested on a chip that ran below its range, and did not say so."""
    doubts = Loops.doubts

    def silent(loops, closure):
        found = doubts(loops, closure)
        loops.assumed.clear()
        return found

    monkeypatch.setattr(Loops, "doubts", silent)


def without_orders(monkeypatch):
    monkeypatch.setattr(ChipBoundary, "_close", lambda *_: [])
    monkeypatch.setattr(distances, "_orders", lambda *_: [])


def without_other_switching_points(monkeypatch):
    observe = ChipBoundary.observe

    def certain(boundary, waves):
        view = observe(boundary, waves)
        return replace(view, uncertain=frozenset(fact for fact in view.uncertain if isinstance(fact, Pair)))

    monkeypatch.setattr(ChipBoundary, "observe", certain)
    monkeypatch.setattr(ChipBoundary, "_crowded", lambda *_: [])


def without_other_pad_levels(monkeypatch):
    monkeypatch.setattr(Outcomes, "_try_unknown_pads", lambda *_: None)
    monkeypatch.setattr(Outcomes, "_balance", lambda *_: None)  # The books show it at once.


@pytest.mark.parametrize("family, sabotage", [
    (starts, without_assumptions), (crossings, without_orders), (ramps, without_other_switching_points),
    (unknown_pads, without_other_pad_levels)], ids=lambda item: item.__name__)
def test_campaign_finds_what_a_missing_safeguard_lets_through(family, sabotage, monkeypatch):
    if family is starts:
        intact = campaign(starts, 1)
        assert intact.statuses["closed"] == 1 and not any(intact.contradictions.values())
    sabotage(monkeypatch)
    tally = campaign(family, 1 if family is starts else 100)
    print(sabotage.__name__, dict(tally.statuses), {kind: list(found)[:5] for kind, found in tally.contradictions.items() if found})
    assert any(tally.contradictions.values())


def test_oracle_agrees_with_a_closed_form():
    """An inverter that reads its own output through a slope: 4 us of latency, and 5 us from 0 V to 1.65 V."""
    world = World(100.0, STEADY, None, {A: Follower(18, 0.33, 0.0), B: [(0.0, 0.0), (101.0, 0.0)]}, {A: EXACT, B: EXACT})
    rule = {"a": A, "b": B, "latency": 4.0, "time": 10.0, "count": 1}
    truth = Truth(world, Chip({A: EXACT, B: EXACT}, 0, 0.0), Firmware({18: (Inverse, rule)}))
    times = [time for time, _ in truth.pads[18][1:]]
    assert times[0] == Firmware.BOOT
    # The net turns around 4 us after it passed its middle, and first has to come back the same way.
    assert [later - earlier for earlier, later in pairwise(times)] == pytest.approx([9.0, *[8.0] * (len(times) - 2)])
