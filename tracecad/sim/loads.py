"""Build current-demand waveforms for bench loads from an operating sequence.

A datasheet gives a current for each operating state. How long a state lasts depends on the firmware
and the radio protocol, so every duration is the caller's own statement.
"""

import math
from collections.abc import Iterable
from itertools import pairwise
from typing import NamedTuple

_ESP32 = "Espressif ESP32 Series datasheet v5.3"
_ESP32_MINI = "Espressif ESP32-MINI-1 datasheet v1.8"


class Phase(NamedTuple):
    """One operating state: a constant demand that lasts for a while."""

    current_a: float
    duration_s: float


class StateCurrent(NamedTuple):
    """What a datasheet prints for one operating state under one test condition: a range, or one figure twice."""

    minimum_a: float
    maximum_a: float
    source: str


# 3.3 V, 25 °C. The two tables answer different questions, so they are not the ends of one range. The chip's figures
# are typical, and its transmitters send only half of the time. The module's are peaks while it sends without a pause:
# size a supply with those, and give the pauses their own phases. Boot, flash writes and Bluetooth have no published
# value; state an assumption for them. The module needs a supply of at least 0.5 A (ESP32-MINI-1 table 14).
ESP32_CHIP = {
    "transmit_80211b": StateCurrent(0.240, 0.240, f"{_ESP32} table 5-4, +19.5 dBm, 50 % duty"),
    "transmit_80211g": StateCurrent(0.190, 0.190, f"{_ESP32} table 5-4, +16 dBm, 50 % duty"),
    "transmit_80211n": StateCurrent(0.180, 0.180, f"{_ESP32} table 5-4, +14 dBm, 50 % duty"),
    "receive": StateCurrent(0.095, 0.100, f"{_ESP32} table 5-4"),
    "modem_sleep_240mhz": StateCurrent(0.030, 0.068, f"{_ESP32} table 4-2, dual core"),
    "modem_sleep_160mhz": StateCurrent(0.027, 0.044, f"{_ESP32} table 4-2, dual core"),
    "modem_sleep_80mhz": StateCurrent(0.020, 0.031, f"{_ESP32} table 4-2, dual core"),
    "light_sleep": StateCurrent(0.8e-3, 0.8e-3, f"{_ESP32} table 4-2"),
    "deep_sleep": StateCurrent(10e-6, 150e-6, f"{_ESP32} table 4-2, RTC timer only or with the ULP coprocessor"),
}
ESP32_MINI_1_PEAK = {
    "transmit_80211b": StateCurrent(0.379, 0.379, f"{_ESP32_MINI} table 16, 19.5 dBm, 100 % duty"),
    "transmit_80211g": StateCurrent(0.276, 0.276, f"{_ESP32_MINI} table 16, 15 dBm, 100 % duty"),
    "transmit_80211n": StateCurrent(0.258, 0.260, f"{_ESP32_MINI} table 16, 13 dBm, 20 and 40 MHz, 100 % duty"),
    "receive": StateCurrent(0.112, 0.118, f"{_ESP32_MINI} table 16, 20 and 40 MHz"),
}


def _finite(name: str, value: float, *, positive: bool) -> float:
    """The value as a float. Comparisons alone would accept NaN, and True as 1."""
    number = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if not number or value < 0 or (positive and value == 0):
        raise ValueError(f"{name} must be a finite {'positive' if positive else 'nonnegative'} number")
    return float(value)


def bursts(count: int, peak: Phase, rest: Phase) -> list[Phase]:
    """A transmission that repeats, with the state between two transmissions."""
    return [phase for _ in range(count) for phase in (peak, rest)]


def load_current(phases: Iterable[Phase], *, edge_s: float, knee_v: float) -> dict:
    """The `current` of a bench load that runs through the phases from time zero.

    A change starts when its phase starts and takes `edge_s`. The last phase holds until the bench ends.
    """
    edge_s = _finite("edge_s", edge_s, positive=True)
    phases = [Phase(_finite("phase current", amps, positive=False), _finite("phase duration", seconds, positive=True))
              for amps, seconds in phases]
    if not phases:
        raise ValueError("a load profile needs at least one phase")
    if any(phase.duration_s <= edge_s for phase in phases):
        raise ValueError("each phase must be longer than an edge")
    points = [[0.0, phases[0].current_a]]
    start = 0.0
    for before, after in pairwise(phases):
        start += before.duration_s
        points += [[start, before.current_a], [start + edge_s, after.current_a]]
    points.append([start + phases[-1].duration_s, phases[-1].current_a])
    return {"kind": "pwl", "value": points[0][1], "knee_v": knee_v, "points": points}
