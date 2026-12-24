"""One valid chip with its firmware and its circuit, solved exactly and event by event.

This is the truth that a verdict of the closed loop is held against, so it uses nothing of the engine. A chip is one
choice of everything that its datasheet leaves open. All times are in microseconds.
"""

import heapq
import math
from dataclasses import dataclass, replace
from itertools import pairwise
from random import Random

VDD = 3.3
POWER_ON_V, POWER_OFF_V = 2.0, 1.8
_SIMULTANEOUS = 1e-7
_LEAST_MARGIN_V = 1e-9
_MOST_EVENTS = 5000

Line = list[tuple[float, float]]
Pad = tuple[int, str]


def value_at(line: Line, time: float) -> float:
    for (start, before), (end, after) in pairwise(line):
        if time <= end:
            return before if time <= start else before + (after - before) * (time - start) / (end - start)
    return line[-1][1]


def first_time(line: Line, supply: Line, share: float, now: float, *, above: bool, offset: float = 0.0) -> float:
    """When the line next is above, or below, this share of the supply plus the offset."""
    sign = 1 if above else -1

    def margin(time: float) -> float:
        return sign * (value_at(line, time) - share * value_at(supply, time) - offset)

    start, before = now, margin(now)
    if before > _LEAST_MARGIN_V:
        return now
    for time in sorted({time for time, _ in (*line, *supply) if time > now}):
        after = margin(time)
        if after > _LEAST_MARGIN_V:
            return start + (time - start) * max(-before, 0.0) / (after - before)
        start, before = time, after
    return math.inf


# Firmware

class Rule:
    """One habit of a firmware.

    Its answers are pairs of a delay and what happens then: a pad level, or a tag that comes back to `timer`.
    """

    def __init__(self, a: str, b: str, latency: float, time: float, count: int):
        self.a, self.b, self.latency, self.time, self.count = a, b, latency, time, count

    def start(self, levels: dict[str, int]) -> list[tuple[float, object]]:
        return [(0.0, "0")]

    def edge(self, channel: str, value: int, levels: dict[str, int]) -> list[tuple[float, object]]:
        return self.rise(channel) if value else []

    def rise(self, channel: str) -> list[tuple[float, object]]:
        return []

    def timer(self, tag: object, levels: dict[str, int]) -> list[tuple[float, object]]:
        return []


class First(Rule):
    """High if input a is the first to rise."""

    seen = False

    def rise(self, channel):
        first, self.seen = not self.seen, True
        return [(self.latency, "1" if channel == self.a else "0")] if first else []


class Apart(Rule):
    """High once the two inputs have differed for some time."""

    changes = 0

    def start(self, levels):
        return [(0.0, "0"), *self._armed(levels)]

    def edge(self, channel, value, levels):
        return self._armed(levels)

    def timer(self, tag, levels):
        return [(0.0, "1")] if tag == (self.changes,) else []

    def _armed(self, levels):
        self.changes += 1
        return [(self.time, (self.changes,))] if levels[self.a] != levels[self.b] else []


class Inverse(Rule):
    """The opposite of input a."""

    def start(self, levels):
        return [(0.0, str(1 - levels[self.a]))]

    def edge(self, channel, value, levels):
        return [(self.latency, str(1 - value))] if channel == self.a else []


class Count(Rule):
    """High from the n-th rise of any input on."""

    rises = 0

    def rise(self, channel):
        self.rises += 1
        return [(self.latency, "1")] if self.rises == self.count else []


class Toggle(Rule):
    """The other level at every rise of any input."""

    level = 0

    def rise(self, channel):
        self.level = 1 - self.level
        return [(self.latency, str(self.level))]


class Look(Rule):
    """High if the two inputs differ at a fixed time after the start."""

    def start(self, levels):
        return [(0.0, "0"), (5 * self.time, "look")]

    def timer(self, tag, levels):
        return [(0.0, str(levels[self.a] ^ levels[self.b]))]


class Pulse(Rule):
    """High for some time at every rise of any input."""

    def rise(self, channel):
        return [(self.latency, "1"), (self.latency + self.time, "0")]


class Beat(Rule):
    """Changes its pad at regular times, whatever the inputs do."""

    def start(self, levels):
        return [(0.0, "0"), (self.time, 1)]

    def timer(self, tag, levels):
        return [(0.0, str(tag)), (self.time, 1 - tag)]


class Unknown(Rule):
    """Nobody can state the pad for some time after the start. The chip can change it at two moments in that time."""

    def start(self, levels):
        return [(0.0, "X"), (self.time / 3, "X"), (2 * self.time / 3, "X"), (self.time, "0")]


class Firmware:
    """One rule for each output, while the chip is on. The engine replays it and the oracle steps it."""

    BOOT = 3.0

    def __init__(self, rules: dict[int, tuple[type[Rule], dict]]):
        self.rules = rules
        self.stop()

    def moved(self, draw: Random, by: float) -> "Firmware":
        """The same firmware with its long times a little off. An answer that is early stands for an input that was."""
        return Firmware({gpio: (kind, options | {name: options[name] + draw.uniform(-by, by) for name in ("time", "latency")
                                                 if options[name] >= 5 * by}) for gpio, (kind, options) in self.rules.items()})

    def stop(self) -> None:
        self._running: dict[int, Rule] = {}
        self._timers: list[tuple[float, int, int, object]] = []
        self._number = 0
        self.levels: dict[str, int] = {}

    def boot(self, now: float, levels: dict[str, int]) -> None:
        self.stop()
        self.levels = dict(levels)
        for gpio in self.rules:
            self._later(now + self.BOOT, gpio, "boot")

    def next_time(self) -> float:
        return self._timers[0][0] if self._timers else math.inf

    def edge(self, now: float, channel: str, value: int) -> None:
        self.levels[channel] = value
        for gpio, rule in self._running.items():
            if channel in (rule.a, rule.b):
                self._schedule(now, gpio, rule.edge(channel, value, self.levels))

    def advance(self, now: float) -> list[Pad]:
        """Every pad that changes up to now."""
        found = []
        while self.next_time() <= now + _LEAST_MARGIN_V:
            time, _, gpio, what = heapq.heappop(self._timers)
            if what == "boot":
                kind, options = self.rules[gpio]
                self._running[gpio] = kind(**options)
                self._schedule(time, gpio, self._running[gpio].start(self.levels))
            elif what in ("0", "1", "X"):
                found.append((gpio, what))
            else:
                self._schedule(time, gpio, self._running[gpio].timer(what, self.levels))
        return found

    def _schedule(self, now: float, gpio: int, answers: list[tuple[float, object]]) -> None:
        for delay, what in answers:
            self._later(now + delay, gpio, what)

    def _later(self, time: float, gpio: int, what: object) -> None:
        self._number += 1
        heapq.heappush(self._timers, (time, self._number, gpio, what))


# Circuit and chip

@dataclass(frozen=True)
class Follower:
    """A net that moves at a constant rate to where one pad pulls it."""

    source: int
    rate: float
    rest: float
    inverted: bool = False
    late: float = 0.0  # The truth has no delay. A solver may be late by less than its tolerance.

    def target(self, level: str) -> float:
        return self.rest if level == "Z" else VDD * ((level == "1") != self.inverted)


@dataclass(frozen=True)
class World:
    """What drives every pin, and what the declaration says about the chip.

    The bands are the guaranteed low and the guaranteed high level of each input, as shares of the supply.
    """

    horizon: float
    supply: Line
    enable: Line | None
    inputs: dict[str, Line | Follower]
    bands: dict[str, tuple[float, float]]
    minimum_low: float = 0.0
    operating_v: tuple[float, float] = (3.0, 3.6)

    def moved(self, draw: Random, by: float, nets: type = object) -> "World":
        """The same circuit with every edge of every net a little late, or only of the nets of one kind."""
        def late(line):
            if line is None or not isinstance(line, nets):
                return line
            if isinstance(line, Follower):
                return replace(line, late=draw.uniform(0, by))
            found, shift = [line[0]], 0.0
            for (before, _), (time, volts) in pairwise(line):
                if time - before > 2 * by:  # Closer corners belong to one edge.
                    shift = draw.uniform(0, by)
                found.append((time + shift, volts))
            return found

        return replace(self, inputs={channel: late(line) for channel, line in self.inputs.items()}, enable=late(self.enable))


@dataclass(frozen=True)
class Chip:
    """One choice of everything a datasheet leaves open.

    Every input falls and rises at its own share of the supply. The seed settles which of two simultaneous events comes
    first, and what a pad does while nobody can state it. Below its range the chip keeps working: the declaration assumes
    that, and the verdict says so.
    """

    levels: dict[str, tuple[float, float]]
    seed: int
    minimum_low: float


class Truth:
    """The only thing that can happen to this chip: always take the next event of all, and let it act."""

    def __init__(self, world: World, chip: Chip, firmware: Firmware):
        self._world, self._chip, self._firmware = world, chip, firmware
        self._draw = Random(chip.seed)
        self._now, self._off_at = 0.0, math.inf
        self._lines = {channel: [(0.0, line.rest), (world.horizon, line.rest)] if isinstance(line, Follower) else line
                       for channel, line in world.inputs.items()}
        self._wanted = dict.fromkeys(firmware.rules, "Z")
        self.pads = {gpio: [(0.0, "Z")] for gpio in firmware.rules}
        self.noticed: list[tuple] = []
        self.shortest_pulse = math.inf
        self._changed: dict[str, float] = {}
        self._on = False
        self.below_range = False
        self._powered = value_at(world.supply, 0.0) > POWER_ON_V
        self._enable_level = self._enabled = world.enable is None or self._level_now("enable", world.enable)
        self._levels = {channel: self._level_now(channel, line) for channel, line in self._lines.items()}
        firmware.stop()
        self._run()

    def _level_now(self, channel: str, line: Line) -> int:
        """How an input starts. Between its two switching points it can be either."""
        falling, rising = self._chip.levels[channel]
        volts, supply = value_at(line, self._now), value_at(self._world.supply, self._now)
        if falling * supply < volts < rising * supply:
            return int(self._draw.random() < 0.5)
        return int(volts > rising * supply)

    def _run(self) -> None:
        self._gate()
        for _ in range(_MOST_EVENTS):
            events = self._events()
            first = min(time for time, _ in events)
            if first >= self._world.horizon:
                return
            time, act = self._draw.choice([event for event in events if event[0] <= first + _SIMULTANEOUS])
            self._now = max(time, self._now)
            act()
        raise RuntimeError("the circuit never settles")

    def _events(self) -> list[tuple]:
        world, now, ground = self._world, self._now, [(0.0, 0.0), (self._world.horizon, 0.0)]

        def supply_passes(volts: float, *, above: bool) -> float:
            return first_time(world.supply, ground, 0.0, now, above=above, offset=volts)

        def switches(channel: str, line: Line, level: int) -> float:
            return first_time(line, world.supply, self._chip.levels[channel][0 if level else 1], now, above=not level)

        found = [(self._off_at, self._switch_off),
                 (supply_passes(POWER_OFF_V if self._powered else POWER_ON_V, above=not self._powered), self._switch_power)]
        found += [(switches(channel, line, self._levels[channel]), lambda channel=channel: self._switch_input(channel))
                  for channel, line in self._lines.items()]
        if world.enable is not None:
            found.append((switches("enable", world.enable, self._enable_level), self._switch_enable))
        if self._on:
            found.append((self._firmware.next_time(), self._step_firmware))
            found += [(supply_passes(world.operating_v[0], above=False), self._leave_range)] * (not self.below_range)
        return found

    # What the events do.

    def _step_firmware(self) -> None:
        for gpio, level in self._firmware.advance(self._now):
            self._wanted[gpio] = level
            self._drive(gpio)

    def _switch_input(self, channel: str) -> None:
        self._levels[channel] = 1 - self._levels[channel]
        if self._on:
            self.shortest_pulse = min(self.shortest_pulse, self._now - self._changed.get(channel, -math.inf))
            self._changed[channel] = self._now
            self.noticed.append((channel, self._levels[channel]))
            self._firmware.edge(self._now, channel, self._levels[channel])

    def _switch_power(self) -> None:
        self._powered = not self._powered
        if self._powered:  # A chip that starts with a low enable has nothing to notice.
            self._enabled, self._off_at = self._enable_level, math.inf
        self._gate()

    def _switch_enable(self) -> None:
        self._enable_level = 1 - self._enable_level
        if self._enable_level:  # A low pulse shorter than this chip needs never counted.
            self._enabled, self._off_at = 1, math.inf
            self._gate()
        else:
            self._off_at = self._now + self._chip.minimum_low

    def _switch_off(self) -> None:
        self._enabled, self._off_at = 0, math.inf
        self._gate()

    def _leave_range(self) -> None:
        self.below_range = True

    def _gate(self) -> None:
        on = bool(self._powered and self._enabled)
        if on == self._on:
            return
        self._on = on
        if on:
            self._levels = {channel: self._level_now(channel, line) for channel, line in self._lines.items()}
            self._firmware.boot(self._now, self._levels)
        self._notice_power(on)
        if not on:
            self._firmware.stop()
            self._wanted = dict.fromkeys(self._wanted, "Z")
        for gpio in self._wanted:
            self._drive(gpio)

    def _notice_power(self, on: bool) -> None:
        """List a start or a switch-off. A start that ends before the firmware runs changes nothing, so it is none."""
        if on:
            self._on_since = self._now
        elif self.noticed[-1][0] == "on" and self._now - self._on_since < Firmware.BOOT:
            self.noticed.pop()
            return
        self.noticed.append(("on", *sorted(self._levels.items())) if on else ("off",))

    def _drive(self, gpio: int) -> None:
        level = self._wanted[gpio]
        if level == "X":
            level = self._draw.choice("01Z")
        if level == self.pads[gpio][-1][1]:
            return
        self.pads[gpio].append((self._now, level))
        for channel, net in self._world.inputs.items():
            if isinstance(net, Follower) and net.source == gpio:
                self._lines[channel] = self._follow(net, value_at(self._lines[channel], self._now), net.target(level))

    def _follow(self, net: Follower, volts: float, target: float) -> Line:
        starts = self._now + net.late
        arrives = starts + abs(target - volts) / net.rate
        corners = [(self._now, volts), (starts, volts), (arrives, target), (max(arrives, self._world.horizon) + 1, target)]
        return [corners[0], *(later for earlier, later in pairwise(corners) if later[0] > earlier[0])]
