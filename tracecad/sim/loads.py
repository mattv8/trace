"""Build current-demand waveforms for bench loads from an operating sequence.

A datasheet gives a current for each operating state. How long a state lasts depends on the firmware
and the radio protocol, so every duration is the caller's own statement.
"""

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
    """The published current range of one operating state."""

    minimum_a: float
    maximum_a: float
    source: str


# 3.3 V, 25 °C. Boot, flash writes and Bluetooth have no published value of their own: state an assumption
# for them. The module needs a supply that delivers at least 0.5 A (ESP32-MINI-1 table 14).
ESP32_CURRENTS = {
    "transmit_80211b": StateCurrent(0.240, 0.379, f"{_ESP32} table 5-4 (50 % duty); {_ESP32_MINI} table 16 (100 % duty)"),
    "transmit_80211g": StateCurrent(0.190, 0.276, f"{_ESP32} table 5-4 (50 % duty); {_ESP32_MINI} table 16 (100 % duty)"),
    "transmit_80211n": StateCurrent(0.180, 0.260, f"{_ESP32} table 5-4 (50 % duty); {_ESP32_MINI} table 16 (100 % duty)"),
    "receive": StateCurrent(0.095, 0.118, f"{_ESP32} table 5-4; {_ESP32_MINI} table 16"),
    "modem_sleep_240mhz": StateCurrent(0.030, 0.068, f"{_ESP32} table 4-2, dual core"),
    "modem_sleep_160mhz": StateCurrent(0.027, 0.044, f"{_ESP32} table 4-2, dual core"),
    "modem_sleep_80mhz": StateCurrent(0.020, 0.031, f"{_ESP32} table 4-2, dual core"),
    "light_sleep": StateCurrent(0.8e-3, 0.8e-3, f"{_ESP32} table 4-2"),
    "deep_sleep": StateCurrent(10e-6, 150e-6, f"{_ESP32} table 4-2, RTC timer only or with the ULP coprocessor"),
}


def bursts(count: int, peak: Phase, rest: Phase) -> list[Phase]:
    """A transmission that repeats, with the state between two transmissions."""
    return [phase for _ in range(count) for phase in (peak, rest)]


def load_current(phases: Iterable[Phase], *, edge_s: float, knee_v: float) -> dict:
    """The `current` of a bench load that runs through the phases from time zero.

    A change starts when its phase starts and takes `edge_s`. The last phase holds until the bench ends.
    """
    phases = list(phases)
    if not phases:
        raise ValueError("a load profile needs at least one phase")
    if any(phase.duration_s <= edge_s for phase in phases):
        raise ValueError("each phase must be longer than an edge")
    if any(phase.current_a < 0 for phase in phases):
        raise ValueError("phase currents must be nonnegative")
    points = [[0.0, float(phases[0].current_a)]]
    start = 0.0
    for before, after in pairwise(phases):
        start += before.duration_s
        points += [[start, float(before.current_a)], [start + edge_s, float(after.current_a)]]
    points.append([start + phases[-1].duration_s, float(phases[-1].current_a)])
    return {"kind": "pwl", "value": points[0][1], "knee_v": knee_v, "points": points}
